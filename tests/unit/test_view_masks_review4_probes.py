# Copyright (c) 2026 Kenneth Stott
# Canary: 8c41e2d7-6a35-4f9b-b0d2-37e5c19a4f68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 4 of fix/view-masks-follow-lineage: probes of whether a masked or row-ruled column
reaches an output of a stored view unmasked (REQ-2131, REQ-2249).

Each probe asserts the safe behaviour. The fixture is review 3's: emp(1){id, name, ssn, salary,
region}, dept(3){id, emp_id, label}, the stored view fx.v(2); a reader has a constant mask on an
emp column, or the row rule ``region = 'east'`` on emp."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest

from tests.unit.test_view_masks_review3_probes import _EAST, _gov, _lineage, _read

pytestmark = pytest.mark.unit

_TRANSFORMS = {"enrich": {"output_columns": [{"name": "score"}]}}


def _traced(definition: str, transforms: dict | None = None) -> dict:
    from provisa.mv.transform_view_rules import output_lineage

    return dict(output_lineage("fx.v", definition, _gov([]), {}, transforms or {}, {}))


# --- the definition's own ORDER BY is the stored table's order -------------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT id, name FROM emp ORDER BY salary",
        "SELECT id, salary AS s FROM emp UNION ALL SELECT id, emp_id FROM dept ORDER BY 2",
    ],
)
def test_the_definitions_own_order_by_reaches_every_output(definition):
    """A build lands the rows in the order its ORDER BY gives them (CREATE TABLE AS / INSERT ...
    SELECT; DuckDB keeps insertion order), so a read of the stored table with no ORDER BY of its
    own, ``row_number() OVER ()`` over it, gives each id its salary rank."""
    assert (1, "salary") in _lineage(definition)["id"]


def test_a_stored_order_by_a_masked_column_masks_the_rows_it_orders():
    items = _read(
        "SELECT id, name FROM emp ORDER BY salary",
        [("id", "integer"), ("name", "varchar")],
        ("salary",),
    )
    assert items["id"] != '"v"."id"'


# --- a function PostgreSQL does not have is no known built-in ---------------------------------------


@pytest.mark.parametrize(
    "call",
    ["split(ssn, ',')", "flatten(ssn)", "struct(ssn)", "generate_date_array(ssn, ssn)"],
)
def test_a_call_sqlglot_types_but_postgresql_lacks_is_taken_to_return_a_set(call):
    """PostgreSQL has no split, flatten, struct or generate_date_array: called in a view, each is a
    user-defined function, which may return a set (the validator says the same of explode,
    sql_validator._EXPLODE_NAMES). sqlglot types each as a scalar of another dialect."""
    assert (1, "ssn") in _lineage(f"SELECT id, {call} AS p FROM emp")["id"]


def test_a_user_split_of_a_masked_value_masks_the_rows_it_makes():
    """Masked, or refused: a user function may also read any table (review 5, lead decision)."""
    try:
        items = _read(
            "SELECT id, split(ssn, ',') AS p FROM emp",
            [("id", "integer"), ("p", "varchar")],
            ("ssn",),
        )
    except PermissionError:
        return
    assert items["id"] != '"v"."id"'


def test_a_schema_qualified_call_named_as_a_transform_is_taken_to_return_a_set():
    """``other.enrich`` is not the registered transform ``enrich`` (which _item reads only
    unqualified): it is another schema's function, which may return a set."""
    assert (1, "ssn") in _traced("SELECT id, other.enrich(ssn) AS s FROM emp", _TRANSFORMS)["id"]


# --- the fail-closed rule holds where it is meant to (green) ----------------------------------------


@pytest.mark.parametrize(
    "call", ["myfunc(ssn)", '"Upper"(ssn)', "pg_catalog.upper(ssn)", "unnest(array[ssn])"]
)
def test_an_unknown_or_set_returning_call_chooses_every_outputs_rows(call):
    assert (1, "ssn") in _lineage(f"SELECT id, {call} AS p FROM emp")["id"]


@pytest.mark.parametrize("call", ["upper(ssn)", "length(ssn)", "coalesce(ssn, 'x')"])
def test_a_known_scalar_built_in_chooses_no_rows(call):
    assert _lineage(f"SELECT id, {call} AS p FROM emp")["id"] == {(1, "id")}


def test_a_registered_transform_returns_one_result_per_row():
    """REQ-1924: the transform's call stands for its outputs and chooses no rows."""
    traced = _traced("SELECT id, enrich(ssn) FROM emp", _TRANSFORMS)
    assert traced["id"] == {(1, "id")}
    assert traced["score"] == {(1, "ssn")}


# --- an unregistered relation narrows by any rule the reader has ------------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT r.id, r.ssn FROM fx.read_emp() AS r(id int, ssn text)",
        "SELECT r.id, r.ssn FROM read_emp() AS r(id int, ssn text)",
    ],
)
def test_a_function_read_as_a_relation_narrows_by_any_rule(definition):
    """A function the engine has that is no built-in may read any table (as the engine's own
    login): it is a relation no registered table, view or command is, and the reader's mask on
    emp.ssn should narrow the read, refused or masked, not serve the stored rows as they are."""
    try:
        items = _read(definition, [("id", "integer"), ("ssn", "varchar")], ("ssn",))
    except PermissionError:
        return
    assert items["ssn"] != '"v"."ssn"'


def test_an_unregistered_table_narrows_by_any_rule():
    with pytest.raises(PermissionError):
        _read("SELECT r.id FROM other.t r", [("id", "integer")], ("ssn",))


def test_a_reader_ruled_only_on_a_table_not_read_gets_the_stored_rows():
    items = _read("SELECT id, label FROM dept", [("id", "integer"), ("label", "varchar")], ("ssn",))
    assert items == {"id": '"v"."id"', "label": '"v"."label"'}


# --- CTEs, recursion and windows (green) ------------------------------------------------------------


def test_a_forward_reference_of_a_recursive_with_is_refused_not_read_as_the_table():
    """WITH RECURSIVE lets ``a`` read the later CTE ``dept``: it is not the registered dept."""
    definition = (
        "WITH RECURSIVE a AS (SELECT id, label FROM dept), "
        "dept AS (SELECT id, ssn AS label FROM emp) SELECT id, label FROM a"
    )
    with pytest.raises(PermissionError):
        _read(definition, [("id", "integer"), ("label", "varchar")], ("ssn",))


def test_a_cte_named_as_its_input_table_is_no_rule_input():
    """A CTE ``emp`` replacing region by a constant must not stand for emp's kept region."""
    definition = (
        "WITH emp AS (SELECT id, name, ssn, salary, 'east' AS region FROM fx.emp) "
        "SELECT id, name FROM emp"
    )
    with pytest.raises(PermissionError):
        _read(definition, [("id", "integer"), ("name", "varchar")], (), _EAST)


def test_a_cte_named_as_its_input_table_is_traced_through_its_body():
    definition = "WITH emp AS (SELECT id, ssn AS name FROM fx.emp) SELECT id, name FROM emp"
    items = _read(definition, [("id", "integer"), ("name", "varchar")], ("ssn",))
    assert items["name"] == "'***'"


@pytest.mark.parametrize("clause", ["SEARCH DEPTH FIRST BY s SET o", "CYCLE s SET o USING p"])
def test_a_recursive_cte_search_or_cycle_column_is_refused(clause):
    definition = (
        "WITH RECURSIVE t(n, s) AS (SELECT id, ssn FROM emp UNION ALL "
        f"SELECT n + 1, s FROM t WHERE n < 3) {clause} SELECT n, o FROM t"
    )
    with pytest.raises(PermissionError):
        _lineage(definition)


def test_a_chained_named_window_reads_every_definition():
    traced = _lineage(
        "SELECT id, row_number() OVER w2 AS rk FROM emp "
        "WINDOW w AS (PARTITION BY region), w2 AS (w ORDER BY salary)"
    )
    assert traced["rk"] == {(1, "salary"), (1, "region")}


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT region, count(*) AS n FROM emp GROUP BY ROLLUP (ssn, region)",
        "SELECT region, count(*) AS n FROM emp GROUP BY DISTINCT region, ssn",
    ],
)
def test_a_grouping_by_a_masked_column_chooses_every_output(definition):
    assert (1, "ssn") in _lineage(definition)["region"]


def test_fetch_with_ties_chooses_rows_by_its_order():
    traced = _lineage("SELECT id FROM emp ORDER BY salary FETCH FIRST 3 ROWS WITH TIES")
    assert (1, "salary") in traced["id"]


def test_a_set_returning_call_in_order_by_under_limit_chooses_rows():
    assert (1, "salary") in _lineage(
        "SELECT id FROM emp ORDER BY generate_series(1, salary) LIMIT 100"
    )["id"]
