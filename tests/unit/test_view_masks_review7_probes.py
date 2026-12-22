# Copyright (c) 2026 Kenneth Stott
# Canary: 27753de9-448f-409f-9cc0-f556d7f1dc79
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 7 of fix/view-masks-follow-lineage (83b962800b): probes of whether a masked, hidden or
row-ruled column reaches an output of a stored view unmasked (REQ-2131, REQ-2249).

Each probe asserts the safe behaviour. The fixture is review 3's: emp(1){id, name, ssn, salary,
region}, dept(3){id, emp_id, label}, the stored view fx.v(2)."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest
from sqlglot import exp

from tests.unit.test_view_masks_review3_probes import _EMP, _gov, _read, _state
from tests.unit.test_view_masks_review5_fixes import _PAIRUP, _reads

pytestmark = pytest.mark.unit

_VIEW = [("id", "integer"), ("ssn", "varchar")]
_BRIDGE = [("emp_id", "integer"), ("score", "double")]


# --- 1: a column hidden on a table a code command is given ----------------------------------------


@pytest.mark.parametrize("history", [False, True])
def test_a_column_hidden_on_a_table_given_to_a_command_is_refused(history):
    """pairup is given all of emp and declares no columns it reads, so the build (run as the
    administrator) computes score from every column of emp, ssn among them. The V-rules judge the
    call's read as ``SELECT * FROM fx.emp`` (sql_validator.view_command_reads), and a star the
    reader is served some columns of reads those, so nothing names ssn. A reader who sees all of
    emp but ssn, with no mask and no rule, is not narrowed (_narrows counts a base table's
    visibility only for an unknown read) and is served the stored score as it is."""
    from provisa.mv.transform_view_rules import reader_rows

    gov = _gov(_BRIDGE)
    gov.visible_columns[1] = frozenset(c for c, _ in _EMP if c != "ssn")
    try:
        read = reader_rows(
            "fx.v",
            2,
            exp.to_table("fx.v"),
            "SELECT c.emp_id, c.score FROM pairup('fx.emp') AS c",
            gov,
            _state(),
            {},
            {"pairup": _PAIRUP},
            frozenset(),
            history=history,
        )
    except PermissionError:
        return
    items = {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}
    assert items["score"] != '"v"."score"'


# --- 2: a cast to a user's type that the review 6 fix does not see --------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, d.label::mytype AS ssn FROM dept d",
        "SELECT d.id, d.label::fx.mytype[] AS ssn FROM dept d",
        "SELECT d.id, ARRAY[d.label]::fx.mytype[] AS ssn FROM dept d",
        "SELECT d.id, CAST(d.label AS fx.mytype ARRAY) AS ssn FROM dept d",
    ],
)
def test_a_cast_to_a_users_type_is_an_unknown_call(definition):
    """``::fx.mytype`` is counted (review 6 #5), but only when the cast's DataType itself names
    the schema: an array of that type holds it one level down (DataType ARRAY, expressions
    [DataType kind=Dot]), and a type named by its bare name (USERDEFINED, kind=Identifier) is a
    user's type as a bare function name is a user's function. Either runs the type's cast or
    input function, or its domain's CHECK."""
    assert _reads(definition)[1] != []


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT r.id, r.ssn FROM dept d, jsonb_to_record(d.label::jsonb) AS r(id int, ssn fx.mytype)",
        "SELECT x.id, x.ssn FROM dept d, "
        "XMLTABLE('/a' PASSING d.label::xml COLUMNS id int PATH 'i', ssn fx.mytype PATH 's') AS x",
    ],
)
def test_a_column_defined_as_a_users_type_is_an_unknown_call(definition):
    """A column definition list (or XMLTABLE's COLUMNS) of a user's type converts each value with
    that type's input function and its domain's CHECK, as a cast to it does."""
    assert _reads(definition)[1] != []


# --- 3: an operator named without a schema that PostgreSQL has none of -----------------------------


def test_an_unqualified_operator_postgresql_lacks_is_an_unknown_call():
    """``OPERATOR(===)`` resolves through the search path to a user's operator: PostgreSQL has no
    ``===``. Only a schema-qualified operator is counted (_engine_syntax)."""
    assert _reads("SELECT d.id, d.label OPERATOR(===) 'x' AS ssn FROM dept d")[1] != []


# --- green: decision (a), json_table and xmltable ---------------------------------------------------


def test_a_users_function_is_refused_by_name_when_the_read_narrows():
    from provisa.mv.transform_view_rules import ViewRelationUntraced

    with pytest.raises(ViewRelationUntraced, match=r"\[V003\].*read_ssn"):
        _read("SELECT d.id, read_ssn(d.emp_id) AS ssn FROM dept d", _VIEW, ("ssn",))


@pytest.mark.parametrize(
    "definition, name",
    [
        (
            "SELECT x.id, x.ssn FROM dept d, "
            "XMLTABLE('/a' PASSING d.label::xml COLUMNS id int PATH 'i', ssn text PATH 's') AS x",
            "xmltable",
        ),
        (
            "SELECT j.id, j.ssn FROM dept d, JSON_TABLE(d.label::jsonb, '$' "
            "COLUMNS (id int PATH '$.id', ssn text PATH '$.s')) AS j",
            "json_table",
        ),
    ],
)
def test_json_table_and_xmltable_are_postgresqls_own_and_refused_by_name_when_narrowed(
    definition, name
):
    """Both read only their arguments: a reader masked only on emp is served the stored rows; a
    reader masked on dept.label, which they read, is refused by name (V003), named as written."""
    from provisa.mv.transform_view_rules import ViewRelationUntraced, reader_rows
    from provisa.security.masking import MaskingRule, MaskType

    assert _reads(definition) == ([], [])
    assert _read(definition, _VIEW, ("ssn",)) == {"id": '"v"."id"', "ssn": '"v"."ssn"'}
    gov = _gov(_VIEW)
    gov.masking_rules[(3, "label")] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    with pytest.raises(ViewRelationUntraced, match=rf"\[V003\].*'{name}'"):
        reader_rows("fx.v", 2, exp.to_table("fx.v"), definition, gov, _state(), {}, {}, frozenset())
