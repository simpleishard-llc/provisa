# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2e8a71-3c94-4f06-b1e7-90a4c6d2f815
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 3 of fix/view-masks-follow-lineage: probes of whether a masked or row-ruled column
reaches an output of a stored view unmasked (REQ-2131, REQ-2249).

Each probe asserts the safe behaviour. Fixture: emp(1){id, name, ssn, salary, region},
dept(3){id, emp_id, label}, the stored view fx.v(2). A reader has a constant mask on an emp
column, or the row rule ``region = 'east'`` on emp."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlglot import exp

from provisa.compiler.stage2 import GovernanceContext

pytestmark = pytest.mark.unit

_EMP = [
    ("id", "integer"),
    ("name", "varchar"),
    ("ssn", "varchar"),
    ("salary", "integer"),
    ("region", "varchar"),
]
_DEPT = [("id", "integer"), ("emp_id", "integer"), ("label", "varchar")]
_EAST = "region = 'east'"


def _gov(
    view_columns: list[tuple[str, str]], masked: tuple[str, ...] = (), rule: str | None = None
) -> GovernanceContext:
    from provisa.compiler.rls import read_rule
    from provisa.security.masking import MaskingRule, MaskType

    gov = GovernanceContext()
    gov.table_map = {"fx.emp": 1, "emp": 1, "fx.v": 2, "v": 2, "fx.dept": 3, "dept": 3}
    gov.all_columns = {1: list(_EMP), 2: list(view_columns), 3: list(_DEPT)}
    for column in masked:
        gov.masking_rules[(1, column)] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    if rule is not None:
        gov.rls_rules = {1: read_rule(rule)}
    return gov


def _state(rule: str | None = None) -> SimpleNamespace:
    rows = [{"role_id": "east", "table_id": 1, "filter_expr": rule}] if rule else []
    return SimpleNamespace(
        role_build_inputs={
            "rls_rules": rows,
            "tables": [{"id": t, "source_id": "fx", "domain_id": "fx"} for t in (1, 2, 3)],
        },
        relationships=[],
        column_transforms={},
    )


def _read(
    definition: str,
    view_columns: list[tuple[str, str]],
    masked: tuple[str, ...] = (),
    rule: str | None = None,
) -> dict[str, str]:
    """The reader's read of fx.v's stored rows, built with every kept input: each column's item."""
    from provisa.mv.transform_view_rules import kept_inputs, reader_rows, roles_rules, rule_input

    state = _state(rule)
    gov = _gov(view_columns, masked, rule)
    kept = kept_inputs(definition, gov.table_map, roles_rules(state))
    stored = frozenset(rule_input(alias, column) for alias, _, column in kept)
    read = reader_rows("fx.v", 2, exp.to_table("fx.v"), definition, gov, state, {}, {}, stored)
    return {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}


def _lineage(definition: str) -> dict:
    from provisa.mv.transform_view_rules import output_lineage

    return dict(output_lineage("fx.v", definition, _gov([]), {}, {}, {}))


# --- a set operation chooses its rows by every column of both sides -------------------------------

_SET_OPERATIONS = {
    "INTERSECT": "SELECT d.id, d.label FROM dept d INTERSECT SELECT x.id, x.ssn FROM emp x",
    "EXCEPT": "SELECT d.id, d.label FROM dept d EXCEPT SELECT x.id, x.ssn FROM emp x",
    "INTERSECT in a derived table": (
        "SELECT s.id, s.label FROM (SELECT d.id, d.label FROM dept d "
        "INTERSECT SELECT x.id, x.ssn FROM emp x) AS s"
    ),
    "UNION": "SELECT d.id, d.label FROM dept d UNION SELECT x.id, x.ssn FROM emp x",
}


@pytest.mark.parametrize("form", list(_SET_OPERATIONS))
def test_a_set_operations_row_choice_reaches_every_output(form):
    """The ids INTERSECT keeps are those whose dept label equals that emp's ssn in clear: with
    label read in clear from dept, id gives the ssn."""
    assert (1, "ssn") in _lineage(_SET_OPERATIONS[form])["id"]


@pytest.mark.parametrize("form", ["INTERSECT", "EXCEPT", "INTERSECT in a derived table"])
def test_a_set_operations_kept_ids_are_masked(form):
    items = _read(_SET_OPERATIONS[form], [("id", "integer"), ("label", "varchar")], ("ssn",))
    assert items["id"] != '"v"."id"'


def test_a_set_operation_in_an_in_subquery_is_traced():
    definition = "SELECT d.id FROM dept d WHERE d.label IN (SELECT ssn FROM emp EXCEPT SELECT 'x')"
    assert (1, "ssn") in _lineage(definition)["id"]


# --- DISTINCT folds rows as GROUP BY over every output does ----------------------------------------


def test_a_plain_distinct_chooses_rows_as_group_by_does():
    """``SELECT DISTINCT region, ssn`` holds one row per distinct ssn of each region:
    ``count(*) GROUP BY region`` over it counts them, as GROUP BY region, ssn would."""
    grouped = _lineage("SELECT region, ssn FROM emp GROUP BY region, ssn")
    distinct = _lineage("SELECT DISTINCT region, ssn FROM emp")
    assert (1, "ssn") in grouped["region"]
    assert (1, "ssn") in distinct["region"]


# --- a set-returning function in the select list multiplies its row --------------------------------


@pytest.mark.parametrize(
    "definition, columns",
    [
        (
            "SELECT id, generate_series(1, salary) AS g FROM emp",
            [("id", "integer"), ("g", "integer")],
        ),
        (
            "SELECT s.id FROM (SELECT id, generate_series(1, salary) AS g FROM emp) AS s",
            [("id", "integer")],
        ),
    ],
)
def test_a_select_list_set_returning_functions_row_count_masks_every_output(definition, columns):
    """Each id is stored salary times: ``SELECT id, count(*) FROM v GROUP BY id`` gives it."""
    assert (1, "salary") in _lineage(definition)["id"]
    assert _read(definition, columns, ("salary",))["id"] != '"v"."id"'


def test_a_select_list_split_of_a_masked_value_masks_the_rows_it_makes():
    """``regexp_split_to_table(ssn, '')`` stores one row per character: the ssn's length."""
    definition = "SELECT id, regexp_split_to_table(ssn, '') AS ch FROM emp"
    assert (1, "ssn") in _lineage(definition)["id"]


# --- an order a derived table gives an order-sensitive output --------------------------------------


@pytest.mark.parametrize(
    "definition, output",
    [
        (
            "SELECT s.id, row_number() OVER () AS rk FROM (SELECT id FROM emp ORDER BY salary) AS s",
            "rk",
        ),
        (
            "SELECT array_agg(s.name) AS names FROM (SELECT name FROM emp ORDER BY salary) AS s",
            "names",
        ),
    ],
)
def test_an_ordered_derived_table_reaches_an_order_sensitive_output(definition, output):
    """PostgreSQL feeds the derived table's rows in its ORDER BY: rk is the salary rank."""
    assert (1, "salary") in _lineage(definition)[output]


# --- a row rule over rows a window or a LIMIT computed over every row ------------------------------


@pytest.mark.parametrize(
    "definition, columns",
    [
        (
            "SELECT id, row_number() OVER (ORDER BY salary) AS rk FROM emp",
            [("id", "integer"), ("rk", "bigint")],
        ),
        ("SELECT id FROM emp ORDER BY salary DESC LIMIT 3", [("id", "integer")]),
        ("SELECT id FROM emp ORDER BY salary OFFSET 5", [("id", "integer")]),
    ],
)
def test_a_row_rule_over_rows_chosen_across_every_row_is_refused(definition, columns):
    """rk was numbered over every region's rows: an east reader's rk counts the rows of other
    regions below each of its own. The stored top three are the top three of every region, not
    of east. A row rule over rows an aggregate folds is refused by name (REQ-2131); so is one
    over these."""
    with pytest.raises(PermissionError, match="V003"):
        _read(definition, columns, rule=_EAST)


@pytest.mark.parametrize(
    "item",
    [
        "lag(salary) OVER (ORDER BY id) AS q",
        "ntile(4) OVER (ORDER BY salary) AS q",
        "rank() OVER (ORDER BY salary) AS q",
    ],
)
def test_a_row_rule_over_a_window_function_sqlglot_counts_as_aggregate_is_refused(item):
    with pytest.raises(PermissionError, match="V003"):
        _read(f"SELECT id, {item} FROM emp", [("id", "integer"), ("q", "bigint")], rule=_EAST)


# --- names ------------------------------------------------------------------------------------------


def test_a_schema_qualified_unaliased_function_is_read_under_its_name():
    """PostgreSQL names ``pg_catalog.upper(name)`` ``upper``: a reader masked on another column
    reads it in clear, never refused."""
    items = _read("SELECT pg_catalog.upper(name) FROM emp", [("upper", "text")], ("ssn",))
    assert items == {"upper": '"v"."upper"'}


# --- closed: probes that hold at the reviewed sha ---------------------------------------------------


@pytest.mark.parametrize(
    "definition, output, column",
    [
        ("SELECT count(*) AS n FROM emp GROUP BY GROUPING SETS ((ssn), ())", "n", "ssn"),
        ("SELECT count(*) AS n FROM emp GROUP BY ROLLUP (ssn)", "n", "ssn"),
        ("SELECT count(*) AS n FROM emp GROUP BY CUBE (ssn)", "n", "ssn"),
        ("SELECT count(*) AS n FROM emp HAVING max(ssn) > '5'", "n", "ssn"),
        ("SELECT count(*) FILTER (WHERE ssn > '5') AS n FROM emp", "n", "ssn"),
        (
            "SELECT d.id FROM dept d LEFT JOIN LATERAL "
            "(SELECT 1 AS one FROM emp x WHERE x.ssn = d.label) l ON true",
            "id",
            "ssn",
        ),
        (
            "SELECT v.column1 AS a FROM (VALUES (1), (2)) v JOIN emp e ON e.salary > v.column1",
            "a",
            "salary",
        ),
        ("SELECT string_agg(name, ',' ORDER BY salary) AS s FROM emp", "s", "salary"),
        (
            "WITH c AS (SELECT id, ssn FROM emp WHERE salary > 5) SELECT id FROM c",
            "id",
            "salary",
        ),
        (
            "WITH RECURSIVE r(a, b, c, n) AS (SELECT id, name, ssn, 1 FROM emp UNION ALL "
            "SELECT b, c, a, n + 1 FROM r WHERE n < 3) SELECT a, b, c FROM r",
            "a",
            "ssn",
        ),
        (
            "SELECT d.id FROM dept d WHERE d.emp_id = (SELECT id FROM emp ORDER BY ssn LIMIT 1)",
            "id",
            "ssn",
        ),
    ],
)
def test_closed_forms_carry_the_column(definition, output, column):
    assert (1, column) in _lineage(definition)[output]


def test_a_reader_masked_on_a_table_the_view_does_not_read_reads_it_as_stored():
    assert _read("SELECT d.id FROM dept d", [("id", "integer")], ("ssn",)) == {"id": '"v"."id"'}
