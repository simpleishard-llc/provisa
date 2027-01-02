# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2f0a64-31be-4c59-8e07-b5a9c6d41f28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2131 (amended 2026-12-24): a view read from its stored rows alone answers a reader a rule
narrows only when its definition is in the plain form: one SELECT over registered tables and views
named directly, joined with ON, each output a column or a call with its own alias, each column one
table's under any engine's rule of letter case. Any other form is refused to that reader by name.
A reader nothing narrows reads the stored rows as before.

``view_plain_form.json`` holds the definitions the rule is checked on, each with the columns its
outputs are computed from (``from``: output, then each (table, column)), or ``refused`` where its
outputs cannot be told, and the views below it that it reads (``views``)."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.rls import ORG_SCOPED_SIGNALS_RULE, read_rule
from provisa.compiler.stage2 import GovernanceContext
from provisa.mv.plain_form import Reading, ViewNotPlain, require_plain
from provisa.mv.transform_view_rules import read_lineage, reader_rows, rule_input
from provisa.mv.view_in_clear import ThroughViews
from provisa.security.masking import MaskingRule, MaskType

pytestmark = pytest.mark.unit

_CASES = json.loads((Path(__file__).parent / "view_plain_form.json").read_text())


def _command(name: str, **outputs: str) -> dict:
    return {
        "name": name,
        "impl_kind": "code_command",
        "kind": "query",
        "arguments": [{"name": "t", "arg_kind": "table_ref"}],
        "output_columns": [{"name": c, "type": kind} for c, kind in outputs.items()],
    }


def _transform(name: str, *outputs: str) -> dict:
    return {"name": name, "output_columns": [{"name": c, "type": "text"} for c in outputs]}


#: The registered tables each group of definitions reads, by id, each column with its type. Table
#: ``view`` is the view read.
_MODELS: dict[str, dict] = {
    "emp": {
        "view": (2, "fx.v"),
        "tables": {
            1: ("fx.emp", "id integer, name varchar, ssn varchar, salary integer, region varchar, tags varchar"),
            3: ("fx.dept", "id integer, emp_id integer, label varchar"),
            4: ("fx.w", "id integer, s varchar"),
        },
        "masked": "ssn",
    },
    "suppliers": {
        "view": (2, "fx.clean_suppliers"),
        "tables": {
            1: ("fx.suppliers", "id integer, raw_address varchar, region varchar"),
            3: ("fx.local_suppliers", "id integer, raw_address varchar, region varchar"),
            4: ("fx.offices", "supplier_id integer, region varchar"),
            20: ("fx.below", "id integer, region varchar"),
        },
        "masked": "raw_address",
    },
    "orders": {
        "view": (3, "sales.v"),
        "tables": {
            1: ("sales.orders", "id integer, region varchar, note varchar"),
            2: ("sales.payments", "id integer, amount integer"),
        },
        "masked": "note",
    },
}  # fmt: skip
_COMMANDS = {
    c["name"]: c
    for c in (
        _command("pairup", emp_id="integer", score="double"),
        _command("rank_suppliers", supplier_id="integer", score="double"),
        _command("rank_orders", id="integer"),
    )
}
_TRANSFORMS = {
    t["name"]: t
    for t in (
        _transform("enrich", "score"),
        _transform("clean_address", "street", "city", "country"),
    )
}


def _gov(model: str, outputs: list[str]) -> GovernanceContext:
    held = _MODELS[model]
    gov = GovernanceContext()
    view_id, view = held["view"]
    gov.table_map = {view: view_id, view.split(".")[1]: view_id}
    for table_id, (name, columns) in held["tables"].items():
        gov.table_map |= {name: table_id, name.split(".")[1]: table_id}
        if model == "orders":
            gov.table_map[f"pg.{name}"] = table_id
        gov.all_columns[table_id] = [tuple(c.split(" ")) for c in columns.split(", ")]
    gov.all_columns[view_id] = [(name, "varchar") for name in outputs]
    return gov


def _state(gov: GovernanceContext, relationships: list[dict] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        relationships=relationships or [],
        column_transforms=_TRANSFORMS,
        entity_held_whole=frozenset(),
        entity_held_inputs=[],
        owned_view_reads=set(),
        source_types={"fx": "postgresql"},
        roles={},
        role_build_inputs={
            # The build keeps the inputs every role's row rule reads, this one's among them.
            "rls_rules": [
                {"role_id": "reader", "table_id": table_id, "filter_expr": rule}
                for table_id, rule in gov.rls_rules.items()
            ],
            "tables": [{"id": i, "source_id": "fx", "domain_id": "fx"} for i in range(1, 30)],
        },
    )


def _read(
    definition: str,
    gov: GovernanceContext,
    *,
    model: str = "emp",
    views: dict[str, str] | None = None,
    relationships: list[dict] | None = None,
    **given,
) -> exp.Select:
    view_id, view = _MODELS[model]["view"]
    stored = given.pop("stored", frozenset())
    return reader_rows(
        view,
        view_id,
        exp.to_table(view),
        definition,
        gov,
        _state(gov, relationships),
        views or {},
        _COMMANDS,
        stored,
        **given,
    )


def _items(read: exp.Select) -> dict[str, str]:
    return {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}


def _clear(read: exp.Select) -> set[str]:
    return {e.alias_or_name for e in read.expressions if isinstance(e.this, exp.Column)}


def _narrow(gov: GovernanceContext, table_id: int, column: str, by: str) -> GovernanceContext:
    """``gov`` for a role that reads ``column`` masked, or is not served it."""
    if by == "masked":
        rule = MaskingRule(MaskType.constant, value="***")
        gov.masking_rules[(table_id, column)] = (rule, "varchar")
    else:
        held = {name for name, _ in gov.all_columns[table_id]}
        gov.visible_columns[table_id] = frozenset(held - {column})
    return gov


def _ids(cases: list[dict]) -> list[str]:
    return [case["sql"] for case in cases]


def _outputs(case: dict) -> list[str]:
    """The outputs ``case``'s definition gives; where it says ``refused`` alone, those named in
    the list of its first SELECT, else ``id``."""
    if "from" in case:
        return list(case["from"])
    first = sqlglot.parse_one(case["sql"], read="postgres").find(exp.Select)
    assert first is not None  # each case is a query
    return list(dict.fromkeys(e.alias_or_name for e in first.expressions if e.alias)) or ["id"]


_TRACED = [case for case in _CASES if "from" in case]
_REFUSED = [case for case in _CASES if case.get("refused")]


@pytest.mark.parametrize("by", ["masked", "not served"])
@pytest.mark.parametrize("case", _TRACED, ids=_ids(_TRACED))
def test_an_output_is_never_read_in_clear_by_a_role_narrowed_on_what_it_is_computed_from(case, by):
    model = case["model"]
    for output, columns in case["from"].items():
        for table_id, column in columns:
            gov = _gov(model, list(case["from"]))
            if (table_id, column) not in {
                (t, name) for t, held in gov.all_columns.items() for name, _ in held
            }:
                gov.all_columns[table_id].append((column, "varchar"))
            _narrow(gov, table_id, column, by)
            try:
                read = _read(
                    case["sql"],
                    gov,
                    model=model,
                    views=case.get("views"),
                    relationships=case.get("relationships"),
                )
            except PermissionError as refused:
                assert str(refused).startswith(("[V003]", "[V005]"))
                assert "gives no one output" not in str(refused)  # refused for its form
            else:
                assert output not in _clear(read), (output, table_id, column)


@pytest.mark.parametrize("by", ["masked", "not served"])
@pytest.mark.parametrize("case", _REFUSED, ids=_ids(_REFUSED))
def test_a_definition_that_may_read_any_table_is_refused_to_a_role_narrowed_on_one(case, by):
    model = case["model"]
    gov = _narrow(_gov(model, _outputs(case)), 1, _MODELS[model]["masked"], by)
    with pytest.raises(ViewNotPlain) as refused:
        _read(case["sql"], gov, model=model, views=case.get("views"))
    assert "gives no one output" not in str(refused.value)  # refused for its form


@pytest.mark.parametrize("case", _CASES, ids=_ids(_CASES))
def test_a_role_nothing_narrows_reads_every_definitions_rows_as_stored(case):
    outputs = _outputs(case)
    read = _read(
        case["sql"], _gov(case["model"], outputs), model=case["model"], views=case.get("views")
    )
    assert _clear(read) == set(outputs)
    assert not read.args.get("where")


# --- the plain form is read under the reader's rules ---------------------------------------------

_MASKED = "'***'"


def _masked(definition: str, *outputs: str, **given) -> dict[str, str]:
    """The view as a role reading ``emp.ssn`` masked reads it."""
    return _items(_read(definition, _narrow(_gov("emp", [*outputs]), 1, "ssn", "masked"), **given))


@pytest.mark.parametrize(
    "computed",
    [
        "e.ssn",
        "upper(e.ssn)",
        "e.ssn || '-' || e.name",
        "coalesce(e.ssn, e.name)",
        "e.ssn::text",
        "pg_catalog.md5(e.ssn)",
        "CAST(e.ssn AS text)",
        "substring(e.ssn from 1 for 3)",
        "trim(both ' ' from e.ssn)",
        "position('1' in e.ssn)",
        "split_part(lower(e.ssn), '-', 1)",
        "E.SSN",
    ],
)
def test_an_output_of_a_plain_view_is_masked_where_it_is_computed_from_a_masked_column(computed):
    definition = (
        f"SELECT d.id, {computed} AS x, upper(e.name) AS n "
        "FROM fx.dept AS d JOIN fx.emp AS e ON e.id = d.emp_id WHERE d.label LIKE 'a%'"
    )
    read = _masked(definition, "id", "x", "n")
    assert read == {"id": '"v"."id"', "x": _MASKED, "n": '"v"."n"'}


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT id, name AS x FROM fx.emp WHERE ssn > 'S1'",
        "SELECT d.id, d.label AS x FROM fx.dept d JOIN fx.emp e ON e.id = d.emp_id AND e.ssn = '1'",
        "SELECT d.id, d.label AS x FROM fx.dept d JOIN fx.w w ON w.id = d.emp_id AND w.s = '1'",
        "SELECT w.id, w.id AS x FROM fx.below w",
    ],
)
def test_a_view_whose_rows_a_masked_column_chooses_is_refused(definition):
    views = {
        "fx.w": "SELECT id, upper(ssn) AS s FROM fx.emp",
        "fx.below": "SELECT id FROM fx.emp WHERE ssn > 'S1'",
    }
    gov = _gov("emp", ["id", "x"])
    gov.table_map |= {"fx.below": 20, "below": 20}
    gov.all_columns[20] = [("id", "integer")]
    with pytest.raises(PermissionError, match=r"\[V005\] Column 'ssn' is masked .* WHERE, ON or"):
        _read(definition, _narrow(gov, 1, "ssn", "masked"), views=views)


def test_an_output_named_as_the_column_it_is_computed_from_is_read_as_computed_from_it():
    read = _masked(
        "SELECT id, upper(ssn) AS ssn, upper(name) AS name FROM fx.emp", "id", "ssn", "name"
    )
    assert read == {"id": '"v"."id"', "ssn": _MASKED, "name": '"v"."name"'}


def test_a_column_transforms_outputs_are_masked_with_what_it_is_given():
    read = _masked("SELECT id, enrich(ssn || name) FROM fx.emp", "id", "score")
    assert read == {"id": '"v"."id"', "score": _MASKED}


def test_every_output_of_a_code_command_is_masked_where_the_table_it_is_given_holds_a_mask():
    for definition in (
        "SELECT * FROM pairup('fx.emp') AS m",
        "SELECT m.emp_id, m.score FROM pairup('fx.emp') AS m",
    ):
        assert _masked(definition, "emp_id", "score") == {"emp_id": _MASKED, "score": _MASKED}


def test_an_output_of_a_code_command_is_null_where_the_table_it_is_given_holds_a_hidden_column():
    gov = _narrow(_gov("emp", ["emp_id", "score"]), 1, "ssn", "not served")
    read = _items(_read("SELECT m.emp_id, m.score FROM pairup('fx.emp') AS m", gov))
    assert read == {"emp_id": "CAST(NULL AS VARCHAR)", "score": "CAST(NULL AS VARCHAR)"}


def test_a_hidden_column_a_plain_view_reads_is_refused_by_name():
    gov = _narrow(_gov("emp", ["id", "x"]), 1, "ssn", "not served")
    with pytest.raises(PermissionError, match=r"\[V003\] Column 'ssn' is not visible"):
        _read("SELECT id, ssn AS x FROM fx.emp", gov)
    with pytest.raises(PermissionError, match=r"\[V003\] Column 'ssn' is not visible"):
        _read("SELECT id, name AS x FROM fx.emp WHERE ssn = 'S1'", gov)
    assert _clear(_read("SELECT id, name AS x FROM fx.emp", gov)) == {"id", "x"}


def test_a_refusal_names_the_view_what_narrows_it_and_the_way_round():
    with pytest.raises(ViewNotPlain) as refused:
        _masked("SELECT region, count(*) AS n FROM fx.emp GROUP BY region", "region", "n")
    said = str(refused.value)
    assert said.startswith("[V003] This role's rules on 'fx.emp' cannot filter view 'fx.v'")
    assert "its definition has GROUP BY" in said
    assert said.endswith("Put grouping, ordering or nesting in an ordinary view on top of it.")


# --- a row rule --------------------------------------------------------------------------------


def _ruled() -> GovernanceContext:
    gov = _gov("emp", ["id", "name"])
    gov.rls_rules = {1: read_rule("region = 'east'")}
    return gov


@pytest.mark.parametrize("alias", ["e", "E", '"E"'])
def test_a_row_rule_filters_a_plain_views_rows_over_the_input_its_build_keeps(alias):
    definition = f"SELECT {alias}.id, {alias}.name FROM fx.emp AS {alias}"
    kept = rule_input(alias.strip('"'), "region")
    read = _read(definition, _ruled(), stored=frozenset({kept}))
    assert read.args["where"].this.sql(dialect="postgres") == f'"v"."{kept}" = \'east\''


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, e.name FROM fx.dept d LEFT JOIN fx.emp e ON e.id = d.emp_id",
        "SELECT e.id, e.name FROM fx.emp e FULL JOIN fx.dept d ON e.id = d.emp_id",
        "SELECT id, name FROM fx.emp ORDER BY id LIMIT 1",
        "SELECT DISTINCT id, name FROM fx.emp",
    ],
)
def test_a_row_rule_no_filter_of_the_stored_rows_can_hold_is_refused(definition):
    with pytest.raises(ViewNotPlain, match="V003.*'fx.emp'"):
        _read(definition, _ruled(), stored=frozenset({rule_input("e", "region")}))


_EVERY_READ = [
    (
        "SELECT p.id, w.s AS name FROM fx.emp AS p JOIN fx.w AS w ON w.id = p.id + 1",
        {"fx.w": "SELECT id, name AS s FROM fx.emp"},
    ),
    (
        "SELECT p.id, w.s AS name FROM fx.emp AS p JOIN fx.w AS w ON w.id = p.salary",
        {"fx.w": "SELECT id, name AS s FROM fx.emp"},
    ),
    (
        "SELECT p.id, m.score AS name "
        "FROM pairup('fx.emp') AS m JOIN fx.emp AS p ON p.id <> m.emp_id",
        {},
    ),
]


@pytest.mark.parametrize("definition, views", _EVERY_READ)
def test_a_row_rule_is_held_over_every_read_of_its_table(definition, views):
    kept = frozenset({rule_input("p", "region")})
    with pytest.raises(PermissionError, match="V003.*'fx.emp'") as refused:
        _read(definition, _ruled(), views=views, stored=kept)
    assert "no one output" not in str(refused.value)


# --- the views it reads ------------------------------------------------------------------------


def test_a_view_a_plain_view_reads_is_read_as_plainly():
    over = "SELECT w.id, w.s FROM fx.w AS w"
    plain = {"fx.w": "SELECT id, upper(ssn) AS s FROM fx.emp"}
    assert _masked(over, "id", "s", views=plain) == {"id": '"v"."id"', "s": _MASKED}
    folded = {"fx.w": "SELECT max(id) AS id, max(ssn) AS s FROM fx.emp"}
    with pytest.raises(ViewNotPlain, match="reads view 'fx.w', whose own definition calls max"):
        _masked(over, "id", "s", views=folded)


def test_a_view_below_that_nothing_narrows_may_be_of_any_form():
    folded = {"fx.w": "SELECT max(id) AS id, max(label) AS s FROM fx.dept"}
    over = "SELECT w.id, w.s, e.ssn AS x FROM fx.w AS w JOIN fx.emp AS e ON e.id = w.id"
    read = _masked(over, "id", "s", "x", views=folded)
    assert read == {"id": '"v"."id"', "s": '"v"."s"', "x": _MASKED}


_FORMS = [
    # a row, whole or as text, and a value of one
    "SELECT e.id, enrich(e) FROM fx.emp AS e",
    "SELECT e.id, e.*::text AS x FROM fx.emp AS e",
    "SELECT e.id, (SELECT e.name) AS x FROM fx.emp AS e",
    "SELECT e.id, unnest(ARRAY[e.name]) AS x FROM fx.emp AS e",
    "SELECT e.id, u AS x FROM fx.emp AS e CROSS JOIN unnest(ARRAY[e.name]) AS u",
    "SELECT e.id, u.x FROM fx.emp AS e CROSS JOIN LATERAL (VALUES (e.name)) AS u(x)",
    "SELECT e.id, u.x FROM fx.emp AS e, unnest(ARRAY[e.name]) WITH ORDINALITY AS u(x, n)",
    # the columns of a table or of a nested query named anew
    "SELECT id, x FROM fx.emp AS p(id, x, name)",
    "SELECT p.id, p.a AS x FROM (SELECT id, name, region FROM fx.emp) AS p(id, b, a)",
    'SELECT p.id, p.x FROM (SELECT id, name AS "X", region AS x FROM fx.emp) AS p',
    # a star over a relation whose columns are named beside it
    "SELECT v.*, p.id, p.name AS x, p.region FROM fx.emp AS p, (VALUES ('e')) AS v(\"Region\")",
    "SELECT v.*, p.id, p.name AS x, p.region FROM fx.emp AS p, (SELECT 'e') AS v(\"Region\")",
    "SELECT v.*, p.id, p.name AS x, p.region FROM fx.emp AS p, unnest(ARRAY['e']) AS v(\"Region\")",
    "SELECT v.*, p.id, p.name AS x, p.region FROM fx.emp AS p, LATERAL (SELECT 'e') AS v(\"Region\")",
    "WITH v(\"Region\") AS (SELECT 'e') SELECT v.*, p.id, p.name AS x, p.region FROM fx.emp AS p, v",
    # rows grouped, or chosen, below or above
    "SELECT q.id, q.n AS x FROM (SELECT name, max(id) AS id, count(*) AS n FROM fx.emp GROUP BY name) q",
    "SELECT DISTINCT ON (ssn) id, name AS x FROM fx.emp ORDER BY ssn",
    "SELECT id, name AS x FROM fx.emp ORDER BY ssn LIMIT 1",
    "SELECT max(id) AS id, max(name) AS x FROM fx.emp",
]


@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("by", ["a mask", "a row rule"])
@pytest.mark.parametrize("definition", _FORMS)
def test_any_other_form_is_refused_whatever_narrows_the_role(definition, by, history):
    gov = _gov("emp", ["id", "x"])
    if by == "a mask":
        _narrow(gov, 1, "ssn", "masked")
    else:
        gov.rls_rules = {1: read_rule("region = 'east'")}
    with pytest.raises(ViewNotPlain):
        _read(definition, gov, history=history, **({"key": ("id",)} if history else {}))


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, u.x FROM fx.dept AS d CROSS JOIN unnest(lookup()) AS u(x)",
        "SELECT d.id, u.x FROM fx.dept AS d CROSS JOIN unnest(ARRAY[d.label]) AS u(x)",
        "SELECT d.id, g AS x FROM fx.dept AS d CROSS JOIN generate_series(1, 2) AS g",
        "SELECT d.id, (d).other AS x FROM fx.dept AS d",
        "SELECT d.id, lookup(d.id) AS x FROM fx.dept AS d",
        "SELECT d.id, fx.upper(d.label) AS x FROM fx.dept AS d",
        "SELECT d.id, d.label OPERATOR(fx.||) 'a' AS x FROM fx.dept AS d",
        "SELECT d.id, d.label::fx.t AS x FROM fx.dept AS d",
        "WITH RECURSIVE a AS (SELECT id, ssn AS x FROM emp), emp AS (SELECT 1 AS id, 'q' AS ssn) "
        "SELECT id, x FROM a",
    ],
)
def test_what_may_read_a_table_it_does_not_name_is_refused_to_a_role_narrowed_on_another(
    definition,
):
    with pytest.raises(ViewNotPlain, match="tables it may read"):
        _masked(definition, "id", "x")


def test_a_listed_call_is_one_of_one_row_whatever_it_is_given():
    for call in (
        "embed(d.label)",
        "initcap(d.emp_id)",
        "initcap(d.label, d.label)",
        "pg_catalog.md5(d.id)",
    ):
        definition = f"SELECT d.id, {call} AS x FROM fx.dept AS d"
        assert _masked(definition, "id", "x") == {"id": '"v"."id"', "x": '"v"."x"'}
    embedded = "SELECT id, embed(ssn) AS x FROM fx.emp"
    assert _masked(embedded, "id", "x") == {"id": '"v"."id"', "x": _MASKED}


def test_a_table_a_role_is_served_nothing_of_does_not_narrow_it():
    unknown = "SELECT d.id, lookup(d.id) AS x FROM fx.dept AS d"
    gov = _gov("emp", ["id", "x"])
    gov.visible_columns[1] = frozenset()
    assert _clear(_read(unknown, gov)) == {"id", "x"}
    # It does on a view that reads the table.
    with pytest.raises(ViewNotPlain, match="'fx.emp'"):
        _read("SELECT max(id) AS id, max(name) AS x FROM fx.emp", gov)


def test_a_computed_column_is_masked_as_what_it_is_computed_from():
    gov = _narrow(_gov("emp", ["id", "x"]), 1, "ssn", "masked")
    gov.computed_columns[1] = [("label", sqlglot.parse_one("name || ssn", read="postgres"))]
    for given in ("e.label", "upper(e.label)"):
        read = _items(_read(f"SELECT e.id, {given} AS x FROM fx.emp AS e", gov))
        assert read == {"id": '"v"."id"', "x": _MASKED}


_KEYED = [
    {"source_table_id": 2, "source_column": "emp_id", "target_table_id": 1, "target_column": "id"}
]


@pytest.mark.parametrize(
    "definition, emp_id",
    [
        ("SELECT a.emp_id, a.score FROM pairup('fx.emp') AS a", '"v"."emp_id"'),
        ("SELECT * FROM pairup('fx.emp') AS a", '"v"."emp_id"'),
        # The key of a call, by another's output, by another of its own, or computed from it.
        (
            "SELECT b.emp_id, a.score FROM pairup('fx.dept') AS b "
            "JOIN pairup('fx.emp') AS a ON a.score <> b.score",
            _MASKED,
        ),
        ("SELECT a.score AS emp_id, a.emp_id AS score FROM pairup('fx.emp') AS a", _MASKED),
        ("SELECT abs(a.emp_id) AS emp_id, a.score FROM pairup('fx.emp') AS a", _MASKED),
    ],
)
def test_only_the_key_of_the_command_given_the_keyed_table_is_read_as_a_key(definition, emp_id):
    gov = _narrow(_gov("emp", ["emp_id", "score"]), 1, "ssn", "masked")
    read = _items(_read(definition, gov, relationships=_KEYED))
    assert read == {"emp_id": emp_id, "score": _MASKED}


def test_a_key_of_one_command_is_no_key_of_another():
    definition = (
        "SELECT b.emp_id, b.score FROM pairup('fx.emp') AS a "
        "JOIN pairup('fx.dept') AS b ON a.emp_id <> b.emp_id"
    )
    gov = _narrow(_gov("emp", ["emp_id", "score"]), 3, "label", "masked")
    read = _items(_read(definition, gov, relationships=_KEYED))
    assert read == {"emp_id": _MASKED, "score": _MASKED}


@pytest.mark.parametrize(
    "definition, clear",
    [
        ("SELECT a.emp_id, a.score FROM pairup('fx.emp') AS a", {"emp_id"}),
        ("SELECT abs(a.emp_id) AS emp_id, a.score FROM pairup('fx.emp') AS a", set()),
        ("SELECT a.score AS emp_id, a.emp_id AS score FROM pairup('fx.emp') AS a", set()),
        # Another relation's column, only kept equal to the call's own; and the call's own.
        (
            "SELECT d.emp_id, a.score FROM fx.dept AS d JOIN pairup('fx.emp') AS a "
            "ON a.emp_id = d.emp_id",
            set(),
        ),
        (
            "SELECT a.emp_id, d.label AS score FROM fx.dept AS d JOIN pairup('fx.emp') AS a "
            "ON a.emp_id = d.emp_id",
            {"emp_id", "score"},
        ),
        # What a command gives chose the rows: each output tells of all it was given.
        (
            "SELECT d.emp_id, d.label AS score FROM fx.dept AS d JOIN pairup('fx.emp') AS a "
            "ON a.score = d.id",
            set(),
        ),
        ("SELECT a.emp_id, a.score FROM pairup('fx.emp') AS a WHERE a.score > 1", set()),
        ("SELECT id AS emp_id, upper(ssn) AS score FROM fx.emp", {"emp_id"}),
    ],
)
def test_a_column_is_answered_in_clear_exactly_where_the_read_masks_it_not(definition, clear):
    # REQ-259: an entity's key read from stored rows is a key only where the read shows it.
    gov = _narrow(_gov("emp", ["emp_id", "score"]), 1, "ssn", "masked")
    assert _clear(_read(definition, gov, relationships=_KEYED)) == clear
    view_id, view = _MODELS["emp"]["view"]
    views, state = {view: definition}, _state(gov, _KEYED)

    def lineage(_view: str):
        reading = Reading(gov, state, view_id, views, _COMMANDS, lambda _below: None, False, True)
        bodies = require_plain(view, definition, reading)
        return read_lineage(
            view_id, definition, gov, state, views, _COMMANDS, bodies=bodies, expands=True
        )

    through = ThroughViews(gov, views, {}, (), lineage, lambda _view: {1, 3})
    assert {c for c in ("emp_id", "score") if through.answer(view, c) is True} == clear


@pytest.mark.parametrize(
    "body",
    [
        "SELECT id, name AS s FROM fx.emp WHERE ssn = 'S1'",
        "SELECT d.id, d.label AS s FROM fx.dept AS d JOIN fx.emp AS e ON e.ssn = d.label",
        "SELECT id, max(name) AS s FROM fx.emp GROUP BY id, ssn",
        "SELECT id, name AS s FROM fx.emp ORDER BY ssn LIMIT 1",
    ],
)
def test_a_commands_outputs_are_masked_where_the_view_it_is_given_reads_a_masked_column(body):
    definition = "SELECT m.emp_id, m.score FROM pairup('fx.w') AS m"
    read = _masked(definition, "emp_id", "score", views={"fx.w": body})
    assert read == {"emp_id": _MASKED, "score": _MASKED}


# --- a history grouped by what a role reads masked ------------------------------------------------

_EMP_ROWS = [(1, "Ada", "S1", 10, "east", "a"), (2, "Bo", "S1", 20, "east", "b"),
             (3, "Cy", "S2", 30, "west", "c")]  # fmt: skip


@pytest.fixture(params=["duckdb", "postgres"])
def answers(request) -> Iterator[Callable[..., list[tuple]]]:
    """What a statement answers on DuckDB, and on PostgreSQL, over the rows ``definition`` stores as
    ``fx.v``, the ``views`` it reads being there."""
    columns = _MODELS["emp"]["tables"][1][1]
    values = ", ".join(str(row) for row in _EMP_ROWS)

    def made(definition: str, views: dict[str, str]) -> list[str]:
        return [
            "CREATE SCHEMA fx",
            f"CREATE TABLE fx.emp ({columns})",
            f"INSERT INTO fx.emp VALUES {values}",
            *(f"CREATE VIEW {name} AS {sql}" for name, sql in views.items()),
            f"CREATE TABLE fx.v AS {definition}",
        ]

    if request.param == "duckdb":
        import duckdb

        def ask(read: exp.Select, definition: str, views: dict[str, str]) -> list[tuple]:
            with duckdb.connect() as con:
                for statement in made(definition, views):
                    con.execute(statement)
                return sorted(con.execute(read.sql(dialect="duckdb")).fetchall())

        yield ask
        return
    import psycopg

    from tests.governed_pg import governed_database

    dsn = governed_database(request.getfixturevalue("embedded_postgres"), "view_group_key").dsn
    with psycopg.connect(dsn) as con:

        def ask(read: exp.Select, definition: str, views: dict[str, str]) -> list[tuple]:
            with con.transaction(force_rollback=True):
                for statement in made(definition, views):
                    con.execute(statement)  # pyright: ignore[reportArgumentType, reportCallIssue]
                return sorted(con.execute(read.sql(dialect="postgres")).fetchall())  # pyright: ignore[reportArgumentType, reportCallIssue]

        yield ask


_BELOW = {
    "fx.w": "SELECT id, upper(ssn) AS s FROM fx.emp",
    "fx.g": "SELECT max(id) AS c FROM fx.emp GROUP BY ssn",
}


def _history(
    answers: Callable[..., list[tuple]], definition: str, gov: GovernanceContext
) -> list[tuple] | str:
    """What the role ``gov`` is of reads of the history ``definition`` keeps; why not, refused."""
    views = {name: sql for name, sql in _BELOW.items() if name in definition}
    gov.table_map |= {"fx.g": 20, "g": 20}
    gov.all_columns[20] = [("c", "integer")]
    try:
        read = _read(definition, gov, views=views, history=True, key=("k",))
    except ViewNotPlain as refused:
        return str(refused)
    return answers(read, definition, views)


@pytest.mark.parametrize("by", ["masked", "not served"])
@pytest.mark.parametrize(
    "definition",
    [
        "SELECT ssn AS k, count(*) AS n FROM fx.emp GROUP BY ssn",
        "SELECT e.ssn AS k, count(*) AS n FROM fx.emp AS e WHERE e.id > 0 GROUP BY e.ssn",
        "SELECT ssn AS k, count(*) AS n FROM fx.emp GROUP BY 1",
        "SELECT ssn AS k, count(*) AS n FROM fx.emp GROUP BY k",
        "SELECT ssn AS k, count(*) AS n FROM fx.emp GROUP BY region, ssn",
        "SELECT CAST(ssn AS text) AS k, count(*) AS n FROM fx.emp GROUP BY CAST(ssn AS text)",
        "SELECT concat_ws('-', region, ssn) AS k, count(*) AS n FROM fx.emp GROUP BY region, ssn",
        "SELECT CASE WHEN ssn = 'S1' THEN 1 ELSE 2 END AS k, count(*) AS n FROM fx.emp GROUP BY 1",
        # The key no output shows, through a view, and in one.
        "SELECT region AS k, count(*) AS n FROM fx.emp GROUP BY region, ssn",
        "SELECT s AS k, count(*) AS n FROM fx.w GROUP BY s",
        "SELECT c AS k, count(*) AS n FROM fx.g GROUP BY c",
    ],
)
def test_a_history_grouped_by_what_a_role_is_not_shown_is_refused_to_it(answers, definition, by):
    gov = _gov("emp", ["k", "n"])
    told = _history(answers, definition, _narrow(gov, 1, "ssn", by))
    assert isinstance(told, str), told
    assert told.startswith("[V003] This role's rules on 'fx.emp'")
    assert "'fx.v'" in told
    assert "column 'ssn'" in told or "reads view 'fx.g'" in told


@pytest.mark.parametrize(
    "definition, rows",
    [
        ("SELECT ssn AS k, count(*) AS n FROM fx.emp GROUP BY ssn", [("S1", 2), ("S2", 1)]),
        ("SELECT ssn AS k, count(*) AS n FROM fx.emp GROUP BY 1", [("S1", 2), ("S2", 1)]),
        ("SELECT s AS k, count(*) AS n FROM fx.w GROUP BY s", [("S1", 2), ("S2", 1)]),
        ("SELECT c AS k, count(*) AS n FROM fx.g GROUP BY c", [(2, 1), (3, 1)]),
    ],
)
def test_a_role_that_reads_the_key_in_clear_reads_the_grouped_history(answers, definition, rows):
    assert _history(answers, definition, _gov("emp", ["k", "n"])) == rows
    # Narrowed on a column the history does not group by.
    if "fx.emp" in definition:
        gov = _narrow(_gov("emp", ["k", "n"]), 1, "name", "masked")
        assert _history(answers, definition, gov) == rows


def test_what_a_grouped_history_computes_from_a_masked_column_is_masked_beside_a_clear_key(answers):
    definition = "SELECT region AS k, count(ssn) AS n FROM fx.emp GROUP BY region"
    gov = _narrow(_gov("emp", ["k", "n"]), 1, "ssn", "masked")
    gov.all_columns[2] = [("k", "varchar"), ("n", "integer")]
    assert _history(answers, definition, gov) == [("east", None), ("west", None)]


def test_a_history_grouped_by_a_column_computed_from_a_masked_one_is_refused():
    gov = _narrow(_gov("emp", ["k", "n"]), 1, "ssn", "masked")
    gov.computed_columns[1] = [("label", sqlglot.parse_one("name || ssn", read="postgres"))]
    with pytest.raises(ViewNotPlain, match="groups its rows by column 'ssn'"):
        _read("SELECT label AS k, count(*) AS n FROM fx.emp GROUP BY label", gov, history=True)


# --- the definition as it is written -----------------------------------------------------------


@pytest.mark.parametrize(
    "written",
    [
        "SELECT id, name FROM fx.emp TABLESAMPLE BERNOULLI (10)",
        "SELECT id, name FROM fx.emp PIVOT (max(ssn) FOR id IN (1 AS name))",
        "SELECT id, name FROM fx.emp AS e(id, ssn, name)",
        'SELECT id, "Upper"(name) AS name FROM fx.emp',
        "SELECT id, ifnull(name) AS name FROM fx.emp",
    ],
)
def test_a_form_only_the_sql_as_written_holds_is_refused(written):
    modelled = "SELECT id, name FROM fx.emp AS emp"
    assert _clear(_read(modelled, _narrow(_gov("emp", ["id", "name"]), 1, "ssn", "masked")))
    with pytest.raises(ViewNotPlain):
        _masked(modelled, "id", "name", as_written=lambda view: written if view is None else None)


# --- who is narrowed ---------------------------------------------------------------------------


def test_a_view_of_any_form_over_tables_no_rule_narrows_is_read_as_stored():
    """The role is narrowed on emp, which the view does not read, and every call it makes is
    PostgreSQL's own."""
    for definition in (
        "SELECT max(id) AS id, initcap(label) AS x FROM fx.dept GROUP BY label ORDER BY 2 LIMIT 3",
        "WITH c(i, l) AS (SELECT id, label FROM fx.dept) SELECT i AS id, lower(l) AS x FROM c",
        "SELECT s.id, round(s.t / 2, 1) AS x FROM (SELECT id, sum(emp_id) AS t FROM fx.dept "
        "GROUP BY id) s",
        "SELECT id, to_char(now(), 'YYYY') || CASE WHEN id > 1 THEN label ELSE 'x' END AS x "
        "FROM fx.dept",
        "SELECT id, date_trunc('month', now() - interval '1 day') AS x FROM fx.dept",
    ):
        assert _masked(definition, "id", "x") == {"id": '"v"."id"', "x": '"v"."x"'}, definition


def test_an_unregistered_relation_narrows_a_role_a_rule_narrows_anywhere():
    unknown = "SELECT id, s FROM elsewhere.t"
    with pytest.raises(ViewNotPlain, match="V003.*tables it may read"):
        _masked(unknown, "id", "s")
    gov = _gov("emp", ["id", "s"])
    assert _clear(_read(unknown, gov)) == {"id", "s"}
    # The rule that holds every role to its own org's signals narrows no role in particular.
    gov.table_map["signals"] = 9
    gov.rls_rules = {9: ORG_SCOPED_SIGNALS_RULE}
    assert _clear(_read(unknown, gov)) == {"id", "s"}


# --- a name an engine may read in either letter case -------------------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        'SELECT ssn AS a, region AS "A" FROM fx.emp',
        "SELECT region AS name, upper(name) AS x FROM fx.emp",
        'SELECT e.id, "E".ssn AS a FROM fx.emp e JOIN fx.dept "E" ON "E".emp_id = e.id',
        "SELECT id AS a FROM fx.emp e JOIN fx.dept d ON d.emp_id = e.id",
        f"SELECT ssn AS {'a' * 63}x, region AS {'a' * 63}y FROM fx.emp",
    ],
)
def test_a_name_that_is_one_columns_only_in_one_letter_case_is_refused(definition):
    with pytest.raises(ViewNotPlain):
        _masked(definition, "a", "x")


def test_a_view_column_its_definition_does_not_give_is_refused():
    with pytest.raises(ViewNotPlain, match="no one output for its column 'gone'"):
        _masked("SELECT id FROM fx.emp", "id", "gone")


def test_a_column_named_through_its_tables_schema_is_refused():
    """Two tables of one name: an engine may read ``fx.emp.ssn`` as the other's."""
    gov = _narrow(_gov("emp", ["x"]), 1, "ssn", "masked")
    del gov.table_map["emp"]
    gov.table_map["hr.emp"] = 9
    gov.all_columns[9] = [("id", "integer"), ("ssn", "varchar")]
    for read, joined in (("fx", "hr"), ("hr", "fx")):
        for given in (f"{read}.emp.ssn", "emp.ssn", "ssn"):
            definition = (
                f"SELECT {given} AS x FROM {joined}.emp JOIN {read}.emp ON fx.emp.id = hr.emp.id"
            )
            with pytest.raises(ViewNotPlain):
                _read(definition, gov)
