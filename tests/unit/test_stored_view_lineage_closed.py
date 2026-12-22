# Copyright (c) 2026 Kenneth Stott
# Canary: 8c41f2d9-6e3a-4b70-a15d-93e0c7b2f648
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stored view's output carries the lineage of every value a predicate relates it to, of what
chooses its rows (WHERE, HAVING, GROUP BY, DISTINCT ON, ORDER BY under LIMIT), and of the named
window it is computed over; a relationship key is read in clear only when it is the command's key
output and nothing else; a reader whose rules narrow nothing reads the stored rows as they are
(REQ-2131, REQ-2249).

Fixture: emp(1){id, name, ssn, salary, tags}, dept(3){id, emp_id, label}, the stored view fx.v(2).
Each reader has a constant mask on emp.ssn or emp.salary."""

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
    ("tags", "varchar"),
]
_DEPT = [("id", "integer"), ("emp_id", "integer"), ("label", "varchar")]

PAIRUP = {
    "name": "pairup",
    "impl_kind": "code_command",
    "kind": "query",
    "arguments": [{"name": "t", "arg_kind": "table_ref"}],
    "output_columns": [{"name": "emp_id", "type": "integer"}, {"name": "score", "type": "double"}],
}

#: emp.id to the view's emp_id: the relationship a code resolver's set registers.
EMP_TO_VIEW = {
    "source_table_id": 1,
    "target_table_id": 2,
    "source_column": "id",
    "target_column": "emp_id",
    "via_table_id": None,
    "target_function_name": None,
}


def _gov(view_columns: list[tuple[str, str]], masked: tuple[str, ...] = ()) -> GovernanceContext:
    from provisa.security.masking import MaskingRule, MaskType

    gov = GovernanceContext()
    gov.table_map = {"fx.emp": 1, "emp": 1, "fx.v": 2, "v": 2, "fx.dept": 3, "dept": 3}
    gov.all_columns = {1: list(_EMP), 2: list(view_columns), 3: list(_DEPT)}
    for column in masked:
        gov.masking_rules[(1, column)] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    return gov


def _state(relationships: list[dict] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        role_build_inputs={
            "rls_rules": [],
            "tables": [{"id": t, "source_id": "fx", "domain_id": "fx"} for t in (1, 2, 3)],
        },
        relationships=relationships or [],
        column_transforms={},
    )


def _read(
    definition: str,
    view_columns: list[tuple[str, str]],
    masked: tuple[str, ...],
    relationships: list[dict] | None = None,
) -> dict[str, str]:
    """The reader's read of fx.v's stored rows: each column's item, by name."""
    from provisa.mv.transform_view_rules import reader_rows

    read = reader_rows(
        "fx.v",
        2,
        exp.to_table("fx.v"),
        definition,
        _gov(view_columns, masked),
        _state(relationships),
        {},
        {"pairup": PAIRUP},
        frozenset(),
    )
    return {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}


def _lineage(definition: str) -> dict:
    from provisa.mv.transform_view_rules import output_lineage

    return dict(output_lineage("fx.v", definition, _gov([]), {}, {}, {"pairup": PAIRUP}))


_CLEAR_LABEL = '"v"."label"'

# --- HIGH 1: an output a predicate relates to a masked value --------------------------------------

#: Each definition whose ``label`` is a value equal to, or determined by, emp.ssn.
_RELATED = {
    "correlated EXISTS": (
        "SELECT d.label FROM dept d WHERE EXISTS (SELECT 1 FROM emp x WHERE x.ssn = d.label)"
    ),
    "LATERAL": (
        "SELECT d.label FROM dept d CROSS JOIN LATERAL "
        "(SELECT 1 AS one FROM emp x WHERE x.ssn = d.label) l"
    ),
    "tuple IN": "SELECT d.label FROM dept d WHERE (d.label, d.id) IN (SELECT ssn, id FROM emp)",
    "IN with the output on the right": (
        "SELECT d.label FROM dept d JOIN emp x ON x.ssn IN (d.label, 'zzz')"
    ),
    "ROW equality": "SELECT d.label FROM dept d JOIN emp x ON ROW(d.label, 1) = ROW(x.ssn, 1)",
    "ARRAY equality": "SELECT d.label FROM dept d JOIN emp x ON ARRAY[d.label] = ARRAY[x.ssn]",
    "COALESCE on the output side": (
        "SELECT d.label FROM dept d JOIN emp x ON x.ssn = COALESCE(d.label, '')"
    ),
    "lower on both sides": "SELECT d.label FROM dept d JOIN emp x ON lower(d.label) = lower(x.ssn)",
    "a closed range": (
        "SELECT d.label FROM dept d JOIN emp x ON d.label >= x.ssn AND d.label <= x.ssn"
    ),
    "NOT <>": "SELECT d.label FROM dept d JOIN emp x ON NOT (d.label <> x.ssn)",
    "LIKE": "SELECT d.label FROM dept d JOIN emp x ON d.label LIKE x.ssn",
    "BETWEEN subqueries": (
        "SELECT d.label FROM dept d WHERE d.label BETWEEN (SELECT min(ssn) FROM emp) "
        "AND (SELECT min(ssn) FROM emp)"
    ),
}


@pytest.mark.parametrize("form", list(_RELATED))
def test_an_output_a_predicate_relates_to_a_masked_value_is_masked(form):
    items = _read(_RELATED[form], [("label", "varchar")], ("ssn",))
    assert items["label"] != _CLEAR_LABEL


@pytest.mark.parametrize("form", list(_RELATED))
def test_an_output_a_predicate_relates_to_a_value_carries_its_lineage(form):
    assert (1, "ssn") in _lineage(_RELATED[form])["label"]


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, d.label FROM dept d JOIN emp x ON d.label = x.ssn",
        "SELECT d.id, d.label FROM dept d, emp x WHERE d.label = x.ssn",
    ],
)
def test_a_join_condition_chooses_the_rows_of_every_output_as_a_where_does(definition):
    """The stored rows are those whose label matched an ssn in clear: id, written either way,
    tells which, so it carries ssn's lineage too."""
    assert (1, "ssn") in _lineage(definition)["id"]


# --- HIGH 2: a named window is read like an inline OVER clause ------------------------------------


@pytest.mark.parametrize(
    "definition, output, column",
    [
        (
            "SELECT id, row_number() OVER w AS rk FROM emp WINDOW w AS (ORDER BY salary)",
            "rk",
            "salary",
        ),
        (
            "SELECT id, sum(1) OVER w AS cnt FROM emp WINDOW w AS (PARTITION BY ssn)",
            "cnt",
            "ssn",
        ),
        (
            "SELECT id, sum(1) OVER (w2 ROWS UNBOUNDED PRECEDING) AS cnt FROM emp "
            "WINDOW w AS (PARTITION BY ssn), w2 AS (w ORDER BY id)",
            "cnt",
            "ssn",
        ),
    ],
)
def test_a_named_window_is_read_like_an_inline_one(definition, output, column):
    assert (1, column) in _lineage(definition)[output]
    items = _read(definition, [("id", "integer"), (output, "bigint")], (column,))
    assert items[output] != f'"v"."{output}"'
    assert items["id"] == '"v"."id"'


# --- HIGH 3: the relationship key in clear only as the key output itself ---------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT e.ssn AS emp_id, c.score FROM pairup('fx.emp') AS c "
        "JOIN fx.emp AS e ON e.ssn = c.emp_id",
        "SELECT c.emp_id || e.ssn AS emp_id, c.score FROM pairup('fx.emp') AS c "
        "JOIN fx.emp AS e ON e.id = c.emp_id",
        "SELECT c.emp_id, c.score FROM pairup('fx.emp') AS c JOIN fx.emp AS e ON e.ssn = c.emp_id",
    ],
)
def test_a_key_output_holding_another_column_stays_masked(definition):
    items = _read(definition, [("emp_id", "integer"), ("score", "double")], ("ssn",), [EMP_TO_VIEW])
    assert items["emp_id"] != '"v"."emp_id"'


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT * FROM pairup('fx.emp') AS c",
        "SELECT c.emp_id, c.score FROM pairup('fx.emp') AS c",
        "SELECT c.emp_id, c.score FROM (SELECT * FROM pairup('fx.emp')) AS c",
    ],
)
def test_the_key_output_itself_is_masked_only_by_its_key_column(definition):
    view = [("emp_id", "integer"), ("score", "double")]
    items = _read(definition, view, ("ssn",), [EMP_TO_VIEW])
    assert items["emp_id"] == '"v"."emp_id"'
    assert items["score"] != '"v"."score"'
    assert _read(definition, view, ("id",), [EMP_TO_VIEW])["emp_id"] != '"v"."emp_id"'


# --- MEDIUM 4: what chooses the outer query's rows ---------------------------------------------------


@pytest.mark.parametrize(
    "definition, output, column",
    [
        ("SELECT id FROM emp WHERE salary > 100000", "id", "salary"),
        ("SELECT e.id FROM emp e ORDER BY e.salary DESC LIMIT 1", "id", "salary"),
        ("SELECT count(*) AS n FROM emp GROUP BY ssn", "n", "ssn"),
        ("SELECT DISTINCT ON (ssn) id FROM emp ORDER BY ssn, id", "id", "ssn"),
        ("SELECT DISTINCT ON (name) id FROM emp ORDER BY name, salary DESC", "id", "salary"),
        (
            "SELECT id, salary AS s FROM emp UNION ALL SELECT id, salary FROM emp "
            "ORDER BY s DESC LIMIT 1",
            "id",
            "salary",
        ),
        ("SELECT id AS i, salary AS s FROM emp ORDER BY s LIMIT 1", "i", "salary"),
        ("SELECT id AS i, salary FROM emp ORDER BY 2 LIMIT 1", "i", "salary"),
        ("SELECT ssn AS k, count(*) AS n FROM emp GROUP BY k", "n", "ssn"),
        ("SELECT id FROM emp ORDER BY salary FETCH FIRST 1 ROWS ONLY", "id", "salary"),
        ("SELECT max(id) AS id FROM emp GROUP BY name HAVING min(salary) > 0", "id", "salary"),
    ],
)
def test_what_chooses_the_outer_rows_enters_every_outputs_lineage(definition, output, column):
    assert (1, column) in _lineage(definition)[output]
    items = _read(definition, [(output, "integer")], (column,))
    assert items[output] != f'"v"."{output}"'


def test_an_order_without_a_limit_reaches_every_output():
    """Review 4: a build lands its rows in the definition's own order, which a read of the stored
    table with no order of its own is given (tests/unit/test_view_masks_review4_probes.py)."""
    assert _lineage("SELECT id FROM emp ORDER BY salary")["id"] == {(1, "id"), (1, "salary")}


# --- MEDIUM 5: a reader whose rules narrow nothing reads the stored rows as they are -----------------


@pytest.mark.parametrize(
    "item, name",
    [
        ("substr(name, 1, 3)", "substr"),
        ("char_length(name)", "char_length"),
        ("strpos(name, 'a')", "strpos"),
        ("pow(salary, 2)", "pow"),
        ("now()", "now"),
        ("date_part('year', now())", "date_part"),
        ("to_char(salary, '999')", "to_char"),
        ("position('a' in name)", "position"),
    ],
)
def test_an_unaliased_function_is_read_under_the_name_postgresql_gives_it(item, name):
    view = [("id", "integer"), (name, "text")]
    definition = f"SELECT id, {item} FROM emp"
    assert _read(definition, view, ())[name] == f'"v"."{name}"'
    assert _read(definition, view, ("tags",))[name] == f'"v"."{name}"'


@pytest.mark.parametrize(
    "relation",
    [
        "unnest(string_to_array(e.tags, ','), string_to_array(e.name, ',')) AS u(a, b)",
        "unnest(string_to_array(e.tags, ',')) WITH ORDINALITY AS u(a, n)",
        "ROWS FROM (unnest(string_to_array(e.tags, ','))) AS u(a)",
        "my_rows(e.tags) AS u",
    ],
)
def test_a_reader_with_no_mask_reads_an_untraced_relation_as_stored(relation):
    definition = f"SELECT e.id FROM fx.emp AS e CROSS JOIN {relation}"
    assert _read(definition, [("id", "integer")], ()) == {"id": '"v"."id"'}
    with pytest.raises(PermissionError, match="V003"):
        _read(definition, [("id", "integer")], ("tags",))


def test_a_reader_with_no_mask_reads_a_parenthesized_join_as_stored():
    definition = "SELECT j.id FROM (fx.emp AS a JOIN fx.dept AS b ON b.emp_id = a.id) AS j"
    assert _read(definition, [("id", "integer")], ()) == {"id": '"v"."id"'}
    with pytest.raises(PermissionError, match="V003.*a parenthesized join"):
        _read(definition, [("id", "integer")], ("ssn",))


def test_a_reader_with_rules_only_on_tables_the_view_does_not_read_reads_it_as_stored():
    """Every role holds a rule on the signals tables (compiler.rls.org_scoped_signals): a rule
    or mask on a table the definition does not read narrows nothing of it."""
    from provisa.compiler.rls import read_rule
    from provisa.mv.transform_view_rules import reader_rows
    from provisa.security.masking import MaskingRule, MaskType

    definition = "SELECT id, substr(name, 1, 3), date_part('year', now()) FROM fx.emp AS e"
    gov = _gov([("id", "integer"), ("substr", "text"), ("date_part", "double")])
    gov.table_map["signals"] = 9
    gov.rls_rules = {9: read_rule("org_id = 'o'")}
    gov.masking_rules[(9, "body")] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    read = reader_rows(
        "fx.v", 2, exp.to_table("fx.v"), definition, gov, _state(), {}, {}, frozenset()
    )
    items = {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}
    assert items == {c: f'"v"."{c}"' for c in ("id", "substr", "date_part")}


def test_a_definition_reading_an_unregistered_relation_is_traced_for_any_narrowed_reader():
    definition = "SELECT o.id FROM fx.offices AS o"
    assert _read(definition, [("id", "integer")], ()) == {"id": '"v"."id"'}
    with pytest.raises(PermissionError, match="V003.*'o'"):
        _read(definition, [("id", "integer")], ("ssn",))


# --- a set-returning function chooses how many rows each row before it makes ----------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT e.id FROM fx.emp AS e CROSS JOIN LATERAL generate_series(1, e.salary) AS g",
        "SELECT e.id FROM fx.emp AS e, generate_series(1, e.salary)",
        "SELECT e.id FROM fx.emp AS e CROSS JOIN LATERAL (SELECT g FROM generate_series(1, "
        "e.salary) AS g) AS l",
    ],
)
def test_a_set_returning_functions_row_count_is_in_every_outputs_lineage(definition):
    """``SELECT id, count(*) FROM v GROUP BY id`` would give each salary in clear."""
    assert (1, "salary") in _lineage(definition)["id"]
    assert _read(definition, [("id", "integer")], ("salary",))["id"] != '"v"."id"'


# --- a code command read again ----------------------------------------------------------------------


def test_a_recursive_cte_over_a_code_command_is_traced():
    definition = (
        "WITH RECURSIVE r(emp_id, score, n) AS ("
        "SELECT c.emp_id, c.score, 1 FROM pairup('fx.emp') AS c "
        "UNION ALL SELECT c.emp_id, c.score, r.n + 1 FROM r JOIN pairup('fx.emp') AS c "
        "ON c.emp_id = r.emp_id WHERE r.n < 3) "
        "SELECT emp_id, score FROM r"
    )
    found = _lineage(definition)
    assert (1, "ssn") in found["emp_id"] and (1, "ssn") in found["score"]
