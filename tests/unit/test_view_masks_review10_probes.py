# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2e8a71-3c94-4f06-b1e7-90a4c6d2f816
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 10 of fix/view-masks-follow-lineage: a form the lineage trace does not read is refused,
at save and at a narrowed reader's read, and each call is judged by the types of its arguments
(REQ-2131). The fixture is review 3's: emp(1){id, name, ssn, salary, region}, dept(3){id, emp_id,
label}, the stored view fx.v(2)."""

# Requirements: REQ-2131

from __future__ import annotations

import pytest
from sqlglot import exp

from tests.unit.test_mv_register_guard import fake_state  # noqa: F401
from tests.unit.test_view_masks_review3_probes import _DEPT, _EAST, _EMP, _gov, _read, _state

pytestmark = pytest.mark.unit


def _named(*names: str) -> list[tuple[str, str]]:
    return [(name, "varchar") for name in names]


_FORMS = {
    "REPLACE": ("SELECT * REPLACE (ssn AS region) FROM fx.emp", _EMP),
    "RENAME": ("SELECT * RENAME (ssn AS name, name AS ssn) FROM fx.emp", _EMP),
    "EXCEPT under a column list": (
        "SELECT s.a, s.b FROM (SELECT * EXCEPT (id) FROM fx.emp) AS s(a, b, c, d)",
        _named("a", "b"),
    ),
    "EXCEPT under a CTE's column list": (
        "WITH s(a, b, c, d) AS (SELECT * EXCEPT (id) FROM fx.emp) SELECT s.b FROM s",
        _named("b"),
    ),
    "EXCEPT in a UNION": (
        "SELECT * EXCEPT (id) FROM fx.dept UNION ALL SELECT id, ssn FROM fx.emp",
        _named("emp_id", "label"),
    ),
    "UNION BY NAME": (
        "SELECT label, id FROM fx.dept UNION ALL BY NAME SELECT id, ssn AS label FROM fx.emp",
        _named("label", "id"),
    ),
    "GROUP BY ALL": (
        "SELECT ssn, max(region) AS r FROM fx.emp GROUP BY ALL",
        _named("ssn", "r"),
    ),
    "CONNECT BY": (
        "SELECT id FROM fx.emp START WITH ssn = 'S1' CONNECT BY PRIOR id = salary",
        _named("id"),
    ),
    "QUALIFY": (
        "SELECT id FROM fx.emp QUALIFY row_number() OVER (ORDER BY ssn) = 1",
        _named("id"),
    ),
    "PIVOT": (
        "SELECT region FROM fx.emp PIVOT(max(ssn) FOR id IN (1 AS region))",
        _named("region"),
    ),
    "a parameter": ("SELECT @ salary AS x FROM fx.emp", _named("x")),
    "a parenthesized join": (
        "SELECT a.id FROM (fx.emp AS a JOIN fx.dept AS b ON b.label = a.ssn)",
        _named("id"),
    ),
}


@pytest.mark.parametrize("form", list(_FORMS))
def test_a_form_the_trace_does_not_read_is_refused_to_a_narrowed_reader(form):
    definition, columns = _FORMS[form]
    with pytest.raises(PermissionError, match="V003.*does not read"):
        _read(definition, columns, ("ssn", "salary"))


@pytest.mark.parametrize("form", list(_FORMS))
def test_a_reader_nothing_narrows_reads_a_view_of_such_a_form_as_stored(form):
    definition, columns = _FORMS[form]
    assert _read(definition, columns) == {c: f'"v"."{c}"' for c, _ in columns}


@pytest.fixture
def saved(fake_state):  # noqa: F811
    """Whether a view of a definition over emp and dept is accepted (``check_view_calls``)."""
    from provisa.api.admin import schema_common

    def table(table_id: int, name: str, columns: list[tuple[str, str]]) -> dict:
        return {
            "id": table_id,
            "source_id": "s",
            "schema_name": "fx",
            "table_name": name,
            "columns": [{"column_name": c, "data_type": t} for c, t in columns],
        }

    fake_state.tables = [table(1, "emp", _EMP), table(3, "dept", _DEPT)]
    return lambda definition: schema_common.check_view_calls("v", definition)


@pytest.mark.parametrize("form", list(_FORMS))
def test_a_view_of_such_a_form_is_refused_when_it_is_defined(form, saved):
    with pytest.raises(ValueError, match="does not read"):
        saved(_FORMS[form][0])


# --- a PIVOT the model's text leaves out ------------------------------------------------------------


def test_a_pivot_lost_in_the_models_text_is_refused_at_read():
    from provisa.mv.models import MVStatus
    from tests.unit.test_transform_view_read import _answered, _reader
    from tests.unit.test_transform_view_read import _state as _stored_state

    definition = (
        "SELECT id, clean_address(region) FROM (SELECT id, raw_address, region FROM fx.suppliers) "
        "AS q PIVOT(max(raw_address) FOR id IN (1 AS region))"
    )
    with pytest.raises(PermissionError, match="V003.*PIVOT"):
        _answered(
            "SELECT id, city FROM clean_suppliers",
            _stored_state(MVStatus.FRESH, definition=definition),
            _reader(masked=("raw_address",)),
        )


def _stored_reader(definition: str, below: dict[str, str] | None = None, masked=("raw_address",)):
    """What a reader masked on ``masked`` gets of the stored view, defined over ``below``: each a
    materialized view, in the view map as the model build renders it."""
    import sqlglot

    from provisa.core.view_builds import build_id
    from provisa.mv.models import MVDefinition, MVStatus
    from tests.unit.test_transform_view_read import _answered, _items, _reader
    from tests.unit.test_transform_view_read import _state as _stored_state

    state = _stored_state(MVStatus.FRESH, definition=definition)
    gov = _reader(masked=masked)
    for number, (view, sql) in enumerate((below or {}).items(), 20):
        schema, name = view.split(".")
        state.mv_registry.register(
            MVDefinition(
                id=build_id(view),
                source_tables=[],
                target_catalog="mat_store",
                target_schema="org_default_mv_cache",
                target_table=f"mv_{name}",
                sql=sql,
                semantic_sql=sql,
                status=MVStatus.FRESH,
                view_schema=schema,
                view_table=name,
            )  # fmt: skip
        )
        state.view_sql_map[view] = sqlglot.parse_one(sql, read="postgres").sql(dialect="postgres")
        state.role_build_inputs["tables"].append(
            {"id": number, "source_id": "fx", "domain_id": "fx"}
        )
        gov.table_map |= {view: number, name: number}
        gov.all_columns[number] = [("id", "integer"), ("region", "varchar")]
    return _items(_answered("SELECT id, city FROM clean_suppliers", state, gov))


_PIVOTED = "(SELECT id, raw_address, region FROM fx.suppliers) AS q PIVOT(max(raw_address) FOR id IN (1 AS region))"


def test_a_pivot_lost_beside_a_form_left_in_the_text_is_refused_to_every_reader():
    """The text left names no table the PIVOT alone reads: a reader masked on that table alone is
    one nothing narrows, as far as the text says."""
    definition = f"SELECT id, clean_address(region) FROM {_PIVOTED} GROUP BY ALL"
    with pytest.raises(PermissionError, match="V003.*PIVOT"):
        _stored_reader(definition, masked=())


def test_a_pivot_of_a_materialized_view_below_is_refused():
    """The view below is built from its SQL, PIVOT and all; its entry in the view map is a
    rendering without it."""
    below = {"fx.below": f"SELECT id, region FROM {_PIVOTED}"}
    with pytest.raises(PermissionError, match="V003.*PIVOT"):
        _stored_reader("SELECT id, clean_address(region) FROM fx.below", below)


def test_a_materialized_view_below_of_forms_the_trace_reads_is_read():
    below = {"fx.below": "SELECT id, raw_address AS region FROM fx.suppliers"}
    items = _stored_reader("SELECT id, clean_address(region) FROM fx.below", below)
    assert items["city"] != '"clean_suppliers"."city"'
    assert items["id"] == '"clean_suppliers"."id"'


# --- a table whose columns' types are not known -----------------------------------------------------


@pytest.mark.parametrize("columns", [[("id", None), ("emp_id", None), ("label", None)], []])
def test_a_call_of_a_column_of_no_known_type_is_unknown_at_read(columns):
    """A user's ``initcap(integer)`` may read any table: the reader a mask narrows is refused."""
    from provisa.mv.transform_view_rules import column_types, table_reads

    gov = _gov(_named("x"), ("ssn",))
    gov.all_columns[3] = columns
    calls: list[str] = []
    definition = "SELECT initcap(emp_id) AS x, count(emp_id) AS n FROM fx.dept"
    table_reads(definition, gov.table_map, {}, {}, calls=calls, columns=column_types(gov))
    assert calls == ["initcap"]


# --- a name another output of the select list is given ----------------------------------------------

_LATERAL_ALIAS = (
    "SELECT e.id, s.y FROM fx.dept d JOIN fx.emp e ON d.emp_id = e.id, "
    "LATERAL (SELECT e.ssn AS label, label AS y) s"
)
_LATERAL_WHERE = (
    "SELECT e.id FROM fx.dept d JOIN fx.emp e ON d.emp_id = e.id, "
    "LATERAL (SELECT e.ssn AS label WHERE label = 'S1') s"
)


@pytest.mark.parametrize("definition", [_LATERAL_ALIAS, _LATERAL_WHERE])
def test_a_name_only_another_output_is_given_is_refused(definition, saved):
    columns = _named("id", "y") if definition is _LATERAL_ALIAS else _named("id")
    with pytest.raises(PermissionError, match="V003.*'label'"):
        _read(definition, columns, ("ssn",))
    with pytest.raises(ValueError, match="'label'"):
        saved(definition)


def test_a_relations_column_an_output_is_also_given_the_name_of_is_masked_as_either(saved):
    """DuckDB reads ``region`` as emp's; an engine with lateral aliases first, as ssn."""
    definition = "SELECT ssn AS region, upper(region) AS y FROM fx.emp"
    items = _read(definition, _named("region", "y"), ("ssn",))
    assert items["y"] != '"v"."y"' and items["region"] != '"v"."region"'
    saved(definition)


def test_an_aggregate_given_its_columns_own_name_is_read_beside_it(saved):
    """customer360's and agriculture's shipped views are written so."""
    definition = (
        "SELECT region, sum(salary) AS salary, sum(salary) / nullif(count(*), 0) AS mean "
        "FROM fx.emp GROUP BY region"
    )
    saved(definition)
    columns = _named("region", "salary", "mean")
    assert _read(definition, columns, ("ssn",)) == {c: f'"v"."{c}"' for c, _ in columns}
    items = _read(definition, columns, ("salary",))
    assert items["mean"] != '"v"."mean"' and items["region"] == '"v"."region"'


# --- a row rule on a bitemporal view ----------------------------------------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT * REPLACE ('east' AS region) FROM fx.emp",
        "SELECT * RENAME (name AS region, region AS name) FROM fx.emp",
    ],
)
def test_a_row_rule_is_not_held_by_a_modified_star(definition):
    from provisa.mv.transform_view_rules import reader_rows

    gov = _gov(_EMP, (), _EAST)
    with pytest.raises(PermissionError, match="V003"):
        reader_rows(
            "fx.v", 2, exp.to_table("fx.v"), definition, gov, _state(_EAST), {}, {}, frozenset(),
            history=True,
        )  # fmt: skip


# --- two outputs of one name ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT id, ssn AS id, region AS id_1 FROM fx.emp",
        "SELECT id, ssn AS ID FROM fx.emp",
        "SELECT *, ssn AS name FROM fx.emp",
        "SELECT * FROM fx.emp e JOIN fx.dept d ON d.emp_id = e.id",
    ],
)
def test_two_outputs_of_one_name_are_refused(definition, saved):
    with pytest.raises(ValueError, match="names two outputs"):
        saved(definition)
    with pytest.raises(PermissionError, match="V003.*name of two of its outputs"):
        _read(definition, _named("id", "id_1"), ("ssn",))


def test_a_using_joins_shared_column_is_one_output(saved):
    saved("SELECT * FROM fx.emp JOIN (SELECT id, label FROM fx.dept) d USING (id)")


def test_a_name_an_engine_gives_a_derived_tables_second_column_is_refused():
    definition = "SELECT s.id_1 FROM (SELECT id, ssn AS id, region AS id_1 FROM fx.emp) AS s"
    with pytest.raises(PermissionError, match="V003.*'id_1'"):
        _read(definition, _named("id_1"), ("ssn",))


# --- a join nested in a join ------------------------------------------------------------------------


_NESTED = (
    "SELECT g.id, g.label FROM fx.emp e0 JOIN fx.dept g JOIN fx.emp e "
    "ON g.emp_id = e.id AND g.label = e.ssn ON e0.id = g.emp_id"
)


def test_a_nested_join_is_refused(saved):
    with pytest.raises(PermissionError, match="V003.*a nested"):
        _read(_NESTED, _named("id", "label"), ("ssn",))
    with pytest.raises(ValueError, match="a nested"):
        saved(_NESTED)


def test_each_relation_of_a_nested_join_is_one_of_its_select():
    from provisa.mv.transform_view_rules import _alias_of, _relations, _written_tree

    select = _written_tree(_NESTED)
    assert isinstance(select, exp.Select)
    assert [_alias_of(relation) for relation in _relations(select)] == ["e0", "g", "e"]


# --- a call judged by arguments whose types are worked out ------------------------------------------

#: Each argument is no text, so ``initcap`` of it is no function of PostgreSQL's.
_NO_TEXT = [
    "SELECT initcap(d.emp_id) AS x FROM dept d",
    "SELECT initcap(count(*) OVER ()) AS x FROM dept",
    "SELECT initcap(row_number() OVER ()) AS x FROM dept",
    "SELECT initcap(sum(emp_id) FILTER (WHERE true)) AS x FROM dept",
    "SELECT initcap(g.g) AS x FROM dept d, generate_series(1, 3) AS g",
    "SELECT initcap(v.a) AS x FROM (VALUES (1)) v(a)",
    "SELECT initcap(s.label) AS x FROM (SELECT emp_id, label FROM dept) AS s(label, y)",
    "WITH s(label, y) AS (SELECT emp_id, label FROM dept) SELECT initcap(s.label) AS x FROM s",
    "SELECT initcap(t.label) AS x FROM dept AS t(a, label, c)",
    "SELECT initcap(current_date) AS x FROM dept",
    "SELECT initcap(now()) AS x FROM dept",
    "SELECT initcap(extract(year FROM now())) AS x FROM dept",
    "SELECT initcap(ARRAY[1, 2]) AS x FROM dept",
    "SELECT initcap((ARRAY[1])[1]) AS x FROM dept",
    "SELECT initcap(s.emp_id) AS x FROM (SELECT * FROM dept) s",
    "SELECT initcap(-d.emp_id) AS x FROM dept d",
    "SELECT initcap(d.emp_id # 1) AS x FROM dept d",
    "SELECT initcap(d.emp_id & 1) AS x FROM dept d",
    "SELECT initcap(d) AS x FROM dept d",
]


@pytest.mark.parametrize("definition", _NO_TEXT)
def test_a_call_no_overload_takes_the_argument_of_is_refused(definition, saved):
    with pytest.raises(ValueError, match="initcap"):
        saved(definition)


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT initcap(label) AS x FROM dept",
        "SELECT initcap('a') AS x, initcap(NULL) AS y FROM dept",
        "SELECT initcap(s.l) AS x FROM (SELECT * FROM dept) AS s(a, b, l)",
        "SELECT initcap(coalesce(label, 'none')) AS x FROM dept",
        "SELECT initcap(label || '-' || emp_id) AS x FROM dept",
        "SELECT initcap(trim(label)) AS x, upper(substring(label, 1, 2)) AS y FROM dept",
        "SELECT initcap(CASE WHEN emp_id > 1 THEN label ELSE NULL END) AS x FROM dept",
        "SELECT initcap(max(label) OVER (PARTITION BY emp_id)) AS x FROM dept",
        "SELECT initcap(to_char(now(), 'Mon')) AS x FROM dept",
        "SELECT date_trunc('month', now()) AS m, round(avg(salary), 2) AS a FROM emp",
        "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY salary) AS p FROM emp",
        "SELECT string_agg(DISTINCT region, ',') AS r, array_agg(name ORDER BY id) AS n FROM emp",
        "SELECT round(100.0 * sum(salary) / count(*), 1) AS a FROM emp",
        "SELECT lag(salary, 1, 0) OVER (ORDER BY id) AS l, age(now(), current_date) AS a FROM emp",
    ],
)
def test_an_ordinary_call_is_accepted(definition, saved):
    saved(definition)
