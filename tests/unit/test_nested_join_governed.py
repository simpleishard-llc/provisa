# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0c7b1d-93af-4d26-8b54-6f1a2c9e7d30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every table a statement reads is governed wherever the parser hangs it (REQ-039).

``s JOIN g JOIN e ON .. ON ..`` joins ``e`` to ``g``, and the parser hangs that join on ``g``'s own
node; so it does every join after an UPDATE's or a DELETE's first other relation. The governed
relation that takes ``g``'s place carries the join, and ``e`` is no part of what governance put in.
Each statement is governed, lowered to its physical tables and run on DuckDB: the employee table's
mask, row rule and hidden column apply to it there. The lowering's own check (V006) is tested by
itself, on trees governance never made."""

# Requirements: REQ-039, REQ-040, REQ-203, REQ-263

from __future__ import annotations

from typing import Any

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import sql_rewrite, stage2
from provisa.compiler.governed_relation import SOURCE_NAME
from provisa.compiler.rls import read_rule
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.compiler.stage2 import GovernanceContext, governed_tree
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile

_EMP, _DEPT, _SITE = 1, 3, 4
_TABLES = {"emp": _EMP, "dept": _DEPT, "site": _SITE}
_COLUMNS = {
    _EMP: [("id", "integer"), ("ssn", "varchar"), ("region", "varchar")],
    _DEPT: [("id", "integer"), ("emp_id", "integer"), ("label", "varchar")],
    _SITE: [("id", "integer"), ("dept_id", "integer"), ("note", "varchar")],
}
_DATA = """
CREATE SCHEMA fx;
CREATE TABLE fx.emp(id INT, ssn VARCHAR, region VARCHAR);
CREATE TABLE fx.dept(id INT, emp_id INT, label VARCHAR);
CREATE TABLE fx.site(id INT, dept_id INT, note VARCHAR);
INSERT INTO fx.emp VALUES (1, 'SECRET-1', 'east'), (2, 'SECRET-2', 'west');
INSERT INTO fx.dept VALUES (10, 1, 'a'), (20, 2, 'b');
INSERT INTO fx.site VALUES (100, 10, 'n'), (200, 20, 'n');
"""


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        name: TableMeta(
            table_id=tid,
            field_name=name,
            type_name=name.title(),
            source_id="fx",
            catalog_name="fx",
            schema_name="fx",
            table_name=name,
            domain_id="fx",
        )
        for name, tid in _TABLES.items()
    }
    return ctx


def _gov(kind: str = "", **writes: Any) -> GovernanceContext:
    """The role's governance: ``kind`` is what protects the employee table's rows."""
    gov = GovernanceContext(
        table_map={n: t for name, t in _TABLES.items() for n in (name, f"fx.{name}")},
        all_columns={tid: list(columns) for tid, columns in _COLUMNS.items()},
        visible_columns={tid: None for tid in _COLUMNS},
    )
    if kind == "mask":
        rule = MaskingRule(mask_type=MaskType.constant, value="***")
        gov.masking_rules = {(_EMP, "ssn"): (rule, "varchar")}
    elif kind == "rule":
        gov.rls_rules = {_EMP: read_rule("region = 'east'")}
    elif kind == "hidden":
        gov.visible_columns[_EMP] = frozenset({"id", "region"})
    if writes:
        gov.can_write = True
        gov.role_id = "clerk"
        gov.pk_columns = {_SITE: ["id"]}
        columns = [name for name, _ in _COLUMNS[_SITE]]
        gov.write_grants = {
            _SITE: {
                op: {"operation": op, "role": "clerk", "columns": columns}
                for op in ("insert", "update", "delete")
            }
        }
        gov.write_ops = {_SITE: frozenset({"insert", "update", "delete"})}
        gov.write_returns_rows = {_SITE: True}
        gov.write_refused_forms = {_SITE: frozenset()}
    return gov


def _physical(sql: str, gov: GovernanceContext) -> exp.Expr:
    tree = governed_tree(sqlglot.parse_one(sql, read="postgres"), gov)
    return sql_rewrite.lowered_to_physical(tree, _ctx())


def _run(sql: str, gov: GovernanceContext, then: str | None = None) -> list[tuple]:
    physical = _physical(sql, gov)
    text = transpile.written(transpile.duckdb_lowered(physical, generated=False), "duckdb")
    with duckdb.connect() as con:
        con.execute(_DATA)
        rows = con.execute(text).fetchall()
        return rows if then is None else con.execute(then).fetchall()


_FROM = "fx.site s JOIN fx.dept g JOIN fx.emp e ON g.emp_id = e.id ON s.dept_id = g.id"
_NESTED = f"SELECT s.id, e.ssn FROM {_FROM}"
_READS = {
    "one deep": f"{_NESTED} ORDER BY 1",
    "two deep": "SELECT s.id, e.ssn FROM fx.site t JOIN fx.site s JOIN fx.dept g JOIN fx.emp e"
    " ON g.emp_id = e.id ON s.dept_id = g.id ON t.id = s.id ORDER BY 1",
    "outer": "SELECT s.id, e.ssn FROM fx.site s LEFT JOIN fx.dept g INNER JOIN fx.emp e"
    " ON g.emp_id = e.id ON s.dept_id = g.id WHERE e.id IS NOT NULL ORDER BY 1",
    "a subquery": f"SELECT q.id, q.ssn FROM ({_NESTED}) q ORDER BY 1",
    "a CTE": f"WITH q AS ({_NESTED}) SELECT q.id, q.ssn FROM q ORDER BY 1",
    "a UNION branch": f"SELECT id, note FROM fx.site WHERE id < 0 UNION ALL {_NESTED} ORDER BY 1",
    "a lateral": "SELECT s.id, x.ssn FROM fx.site s JOIN fx.dept g JOIN LATERAL"
    " (SELECT e.ssn FROM fx.emp e WHERE e.id = g.emp_id) x ON TRUE ON s.dept_id = g.id ORDER BY 1",
}


@pytest.mark.parametrize("sql", _READS.values(), ids=_READS)
def test_a_nested_joins_table_is_masked(sql):
    assert _run(sql, _gov("mask")) == [(100, "***"), (200, "***")]


@pytest.mark.parametrize("sql", _READS.values(), ids=_READS)
def test_a_nested_joins_table_is_read_under_its_row_rule(sql):
    assert _run(sql, _gov("rule")) == [(100, "SECRET-1")]


@pytest.mark.parametrize("sql", _READS.values(), ids=_READS)
def test_a_nested_joins_hidden_column_is_refused(sql):
    with pytest.raises(PermissionError, match="V003"):
        _physical(sql, _gov("hidden"))


def test_a_hidden_column_read_only_by_the_nested_join_itself_is_refused():
    sql = (
        "SELECT s.id FROM fx.site s JOIN fx.dept g JOIN fx.emp e"
        " ON g.emp_id = e.id AND e.ssn = 'SECRET-1' ON s.dept_id = g.id"
    )
    with pytest.raises(PermissionError, match="V003"):
        _physical(sql, _gov("hidden"))


def test_a_computed_column_read_only_by_the_nested_join_itself_is_served():
    gov = _gov("rule")
    gov.computed_columns = {_DEPT: [("tag", sqlglot.parse_one("label || '!'", read="postgres"))]}
    sql = (
        "SELECT s.id FROM fx.site s JOIN fx.dept g JOIN fx.emp e"
        " ON g.emp_id = e.id AND g.tag = 'a!' ON s.dept_id = g.id"
    )
    assert _run(sql, gov) == [(100,)]


def test_a_subquery_in_a_nested_joins_condition_is_governed():
    sql = (
        "SELECT s.id FROM fx.site s JOIN fx.dept g JOIN fx.site t"
        " ON EXISTS (SELECT 1 FROM fx.emp e WHERE e.ssn = 'SECRET-2') ON s.dept_id = g.id"
    )
    assert _run(sql, _gov("mask")) == []
    assert _run(sql, _gov("rule")) == []


@pytest.mark.parametrize(
    ("kind", "emp"),
    [
        ("mask", [(1, "***", "east"), (2, "***", "west")]),
        ("rule", [(1, "SECRET-1", "east")]),
        ("hidden", [(1, "east"), (2, "west")]),
    ],
)
def test_a_star_over_a_nested_join_reads_every_served_column_in_order(kind, emp):
    """The joins' relations in the order they are written, ``t`` after the nested ``e``."""
    rows = _run(
        f"SELECT * FROM {_FROM} JOIN fx.site t ON t.id = s.id ORDER BY 1",
        _gov(kind),
    )
    site = [(100, 10, "n"), (200, 20, "n")]
    dept = [(10, 1, "a"), (20, 2, "b")]
    assert rows == [s + d + e + s for s, d, e in zip(site, dept, emp)]


def test_an_expanded_star_reads_the_nested_relation_in_its_place():
    """A star read column by column (REQ-1961: a numeric of no recorded size)."""
    gov = _gov()
    gov.all_columns[_SITE] = [("id", "numeric"), ("dept_id", "integer"), ("note", "varchar")]
    rows = _run(f"SELECT * FROM {_FROM} JOIN fx.site t ON t.id = s.id ORDER BY 1", gov)
    assert rows[0] == (100, 10, "n", 10, 1, "a", 1, "SECRET-1", "east", 100, 10, "n")


def test_a_published_name_of_a_nested_joins_table_reads_its_physical_column():
    ctx = _ctx()
    ctx.physical_to_sql = {(_EMP, "ssn"): "taxId", (_DEPT, "emp_id"): "holder"}
    gov = _gov("rule")
    gov.published_name = dict(ctx.physical_to_sql)
    gov.published = {_EMP: {"taxid": "ssn"}, _DEPT: {"holder": "emp_id"}}
    sql = (
        'SELECT s.id, e."taxId" FROM fx.site s JOIN fx.dept g JOIN fx.emp e'
        " ON g.holder = e.id ON s.dept_id = g.id"
    )
    tree = governed_tree(sqlglot.parse_one(sql, read="postgres"), gov)
    physical = sql_rewrite.lowered_to_physical(tree, ctx)
    with duckdb.connect() as con:
        con.execute(_DATA)
        assert con.execute(physical.sql(dialect="duckdb")).fetchall() == [(100, "SECRET-1")]


def test_a_query_in_a_tables_sample_clause_is_governed():
    sql = (
        "SELECT s.id FROM fx.site s TABLESAMPLE BERNOULLI("
        "(SELECT count(*) FROM fx.emp e WHERE e.ssn = 'SECRET-2'))"
    )
    read = [t for t in _physical(sql, _gov("rule")).find_all(exp.Table) if t.name == "emp"]
    assert [t.alias for t in read] == [SOURCE_NAME]
    with pytest.raises(PermissionError, match="V003"):
        _physical(sql, _gov("hidden"))


_UPDATE = (
    "UPDATE fx.site SET note = e.ssn FROM fx.dept g JOIN fx.emp e ON g.emp_id = e.id"
    " WHERE site.dept_id = g.id"
)
_DELETE = (
    "DELETE FROM fx.site USING fx.dept g JOIN fx.emp e ON g.emp_id = e.id"
    " WHERE site.dept_id = g.id AND e.ssn = 'SECRET-2'"
)


def test_a_write_reads_a_table_joined_to_its_first_other_relation_governed():
    notes = "SELECT id, note FROM fx.site ORDER BY id"
    assert _run(_UPDATE, _gov("mask", writes=True), notes) == [(100, "***"), (200, "***")]
    assert _run(_UPDATE, _gov("rule", writes=True), notes) == [(100, "SECRET-1"), (200, "n")]
    assert _run(_DELETE, _gov("mask", writes=True), notes) == [(100, "n"), (200, "n")]
    assert _run(_DELETE, _gov("rule", writes=True), notes) == [(100, "n"), (200, "n")]


@pytest.mark.parametrize("sql", [_UPDATE, _DELETE])
def test_a_write_reading_a_hidden_column_of_a_joined_table_is_refused(sql):
    with pytest.raises(PermissionError, match="V003"):
        _physical(sql, _gov("hidden", writes=True))


def test_a_row_rules_own_nested_join_is_read_as_its_author_wrote_it():
    """The rule's tables are the author's, and each of them is still read."""
    gov = _gov()
    gov.rls_rules = {
        _SITE: read_rule(
            "EXISTS (SELECT 1 FROM fx.site t JOIN fx.dept d JOIN fx.emp m ON d.emp_id = m.id"
            " AND m.region = 'east' ON t.dept_id = d.id WHERE t.id = site.id)"
        )
    }
    assert _run("SELECT s.id FROM fx.site s", gov) == [(100,)]


# -- V006 by itself: trees governance never made ------------------------------------------------


def _relation(table: str, inside: str = "") -> exp.Subquery:
    """A governed relation of ``table`` as governance marks one."""
    relation = sqlglot.parse_one(
        f'SELECT * FROM (SELECT "{SOURCE_NAME}"."id" FROM fx.{table} AS "{SOURCE_NAME}" {inside})'
        f" AS {table}",
        read="postgres",
    ).find(exp.Subquery)
    assert relation is not None
    relation.meta[stage2._GOVERNED] = True
    return relation


def _judge(relation: exp.Expr) -> None:
    tree = exp.select("*").from_(relation, copy=False)
    sql_rewrite.refuse_ungoverned_reads(sql_rewrite.governed_step(tree), _ctx())


_JOINED = "SELECT * FROM fx.site JOIN fx.dept JOIN fx.emp ON TRUE ON TRUE"


def _joined_on(holder: exp.Expr) -> exp.Expr:
    held = next(j for j in sqlglot.parse_one(_JOINED, read="postgres").find_all(exp.Join))
    holder.set("joins", held.this.args["joins"])
    return holder


def test_v006_passes_a_governed_relation_and_its_rules_subquery():
    _judge(_relation("dept"))
    _judge(_relation("dept", "WHERE EXISTS (SELECT 1 FROM fx.site t JOIN fx.emp m ON TRUE)"))


def test_v006_refuses_a_table_joined_to_a_governed_relation():
    with pytest.raises(PermissionError, match="V006.*emp"):
        _judge(_joined_on(_relation("dept")))


def test_v006_refuses_a_table_joined_below_a_governed_relations_own_table():
    relation = _relation("dept")
    source = relation.find(exp.Table)
    assert source is not None
    _joined_on(source)
    with pytest.raises(PermissionError, match="V006.*emp"):
        _judge(relation)


def test_v006_refuses_a_table_read_in_a_governed_tables_sample_clause():
    sample = "TABLESAMPLE BERNOULLI((SELECT count(*) FROM fx.emp))"
    with pytest.raises(PermissionError, match="V006.*emp"):
        _judge(_relation("dept", sample))


def test_v006_refuses_a_table_joined_to_one_left_standing():
    """``RULE_FREE`` is of the reference it marks, or its derived table, and of nothing joined."""
    standing = exp.table_("dept", db="fx")
    standing.meta[sql_rewrite.RULE_FREE] = True
    _judge(standing.copy())
    with pytest.raises(PermissionError, match="V006.*emp"):
        _judge(_joined_on(standing))
    view = _relation("dept")
    view.meta.pop(stage2._GOVERNED)
    view.meta[sql_rewrite.RULE_FREE] = True
    _judge(view.copy())
    with pytest.raises(PermissionError, match="V006.*emp"):
        _judge(_joined_on(view))


def test_v006_does_not_rest_on_governances_own_test(monkeypatch):
    """Governance passing the nested table over is caught by the lowering."""
    monkeypatch.setattr(stage2, "_govern_relations", _only_the_first)
    with pytest.raises(PermissionError, match="V006.*emp"):
        _physical(_READS["one deep"], _gov("mask"))


def _only_the_first(tree: exp.Expr, gov: GovernanceContext, *, only_read: bool) -> None:
    """Governance as it was: a table hung on a governed one is taken for governance's own."""
    for table in list(tree.find_all(exp.Table)):
        if not isinstance(table.parent.parent, exp.Subquery):
            tid = stage2._table_id_for_node(table, gov)
            assert tid is not None
            stage2._governed_relation(table, tid, gov)


# -- through the pipeline's own governance -------------------------------------------------------


async def test_the_pipeline_governs_and_lowers_a_nested_joins_table(monkeypatch):
    from tests.unit.test_governed_relation_source_name import _DUCKDB, _MASK, _physical as physical

    sql = (
        "SELECT z.id, t.fare FROM s.zones z JOIN s.zones y JOIN s.trips t ON y.id = t.id"
        " ON z.id = y.id ORDER BY 1"
    )
    for held, rows in (({"rule": "id = 2"}, [(2, 20)]), ({"mask": _MASK}, [(1, None), (2, None)])):
        tree = await physical(monkeypatch, sql, **held)
        text = transpile.written(transpile.duckdb_lowered(tree, generated=False), "duckdb")
        with duckdb.connect() as con:
            con.execute(_DUCKDB)
            assert con.execute(text).fetchall() == rows
