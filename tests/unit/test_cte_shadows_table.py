# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 1a2a0ff3-a5ed-4c13-b860-cbf951fe7f74
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-203, REQ-039: a name a CTE in scope defines is the CTE, never the registered table of that
name, from the statement a role writes to the one that runs: the rows are PostgreSQL's, read on
DuckDB from the tree the pipeline hands to routing and from the one a direct source is sent."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

import provisa.api.app as app_mod
from provisa.cache.values_cte import InlineRows, with_values_ctes
from provisa.compiler.cte_utils import cte_in_scope, physical_tables
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import TableMeta
from provisa.compiler import sql_rewrite
from provisa.compiler.sql_rewrite import lowered_to_catalog_physical, lowered_to_physical
from provisa.mv.view_inputs import table_refs
from provisa.mv.view_read import sees_everything
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile as T
from tests.unit.test_governed_sql_engine_internals import _state

_PEOPLE, _ZONES, _VIEW, _PERSONNEL = 1, 2, 3, 4

#: A view whose body reads its own CTE, named as the registered table the body never reads.
_VIEW_SQL = "WITH people AS (SELECT 'v' AS ssn, 9 AS id) SELECT people.ssn AS said FROM people"


def _meta(table_id: int, name: str, field: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=field,
        type_name=name.title(),
        source_id="pg",
        catalog_name="pg",
        schema_name="s",
        table_name=name,
        domain_id="s",
    )


def _col(name: str, data_type: str = "integer", visible: str = "analyst") -> dict:
    return {
        "column_name": name,
        "data_type": data_type,
        "embedding": False,
        "native_type": None,
        "visible_to": [visible],
    }


def _table(table_id: int, name: str, columns: list[dict]) -> dict:
    return {
        "id": table_id,
        "source_id": "pg",
        "schema_name": "s",
        "table_name": name,
        "domain_id": "s",
        "columns": columns,
    }


@pytest.fixture
def model(monkeypatch):
    """``s.people``, and ``s.personnel`` served as ``staff``: ssn hidden, pay masked, the rows
    with an id above 1 filtered out; and ``s.zones``, under no rule."""
    st = _state(["*"])
    st.contexts["analyst"].tables = {
        "people": _meta(_PEOPLE, "people", "people"),
        "staff": _meta(_PERSONNEL, "personnel", "staff"),
        "zones": _meta(_ZONES, "zones", "zones"),
    }
    st.tables = [
        *(
            _table(i, n, [_col("id"), _col("pay"), _col("ssn", "varchar", "owner")])
            for i, n in ((_PEOPLE, "people"), (_PERSONNEL, "personnel"))
        ),
        _table(_ZONES, "zones", [_col("id"), _col("name", "varchar")]),
    ]
    st.masking_rules = {
        (i, "analyst"): {"pay": (MaskingRule(mask_type=MaskType.constant, value=None), "integer")}
        for i in (_PEOPLE, _PERSONNEL)
    }
    st.rls_contexts = {"analyst": RLSContext(rules={_PEOPLE: "id = 1", _PERSONNEL: "id = 1"})}
    st.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships"]
    monkeypatch.setattr(app_mod, "state", st, raising=False)
    return st


def _engine() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    for schema in ("pg.s", "s"):
        con.execute(f"CREATE SCHEMA {schema}")
        for table in ("people", "personnel"):
            con.execute(f"CREATE TABLE {schema}.{table}(id INT, pay INT, ssn VARCHAR)")
            con.execute(f"INSERT INTO {schema}.{table} VALUES (1, 5, 'LEAK1'), (2, 7, 'LEAK2')")
        con.execute(f"CREATE TABLE {schema}.zones(id INT, name VARCHAR)")
        con.execute(f"INSERT INTO {schema}.zones VALUES (1, 'a'), (2, 'b')")
    return con


class _Routed(Exception):
    pass


async def _routed(sql: str) -> exp.Expr:
    """The statement the pipeline itself hands to routing."""
    got: list[exp.Expr] = []

    async def routing(tree, *_args, **_kwargs):
        got.append(tree.copy())
        raise _Routed

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=routing)):
        with pytest.raises(_Routed):
            await _pipeline._govern_and_route(sql, "analyst")
    return got[0]


def _rows(tree: exp.Expr) -> list[tuple]:
    written = T.written(T.duckdb_lowered(tree, generated=False), "duckdb")
    return sorted(_engine().execute(written).fetchall(), key=repr)


async def _both(sql: str) -> list[tuple]:
    """The rows of ``sql`` on the engine's route, the same as on the direct route."""
    engine = _rows(await _routed(sql))
    governed = await _pipeline.govern_statement(sql, "analyst")
    direct = _rows(lowered_to_physical(governed.tree.copy(), governed.ctx))
    assert engine == direct
    return engine


_CASES = [
    # the name of the hidden, the masked and the filtered column, each the CTE's own
    ("WITH people AS (SELECT 'x' AS ssn) SELECT people.ssn FROM people", [("x",)]),
    ("WITH people AS (SELECT 'x' AS ssn) SELECT ssn FROM people", [("x",)]),
    ("WITH people AS (SELECT 'x' AS ssn) SELECT * FROM people", [("x",)]),
    ("WITH people AS (SELECT 'x' AS ssn) SELECT p.ssn FROM people AS p", [("x",)]),
    ("WITH people AS (SELECT 3 AS pay) SELECT people.pay FROM people", [(3,)]),
    ("WITH people AS (SELECT 2 AS id) SELECT people.id FROM people", [(2,)]),
    ("WITH people(ssn) AS (SELECT 'x') SELECT people.ssn FROM people", [("x",)]),
    # by the table's semantic name, and by its physical one
    ("WITH staff AS (SELECT 'x' AS ssn) SELECT staff.ssn FROM staff", [("x",)]),
    ("WITH personnel AS (SELECT 'x' AS ssn) SELECT personnel.ssn FROM personnel", [("x",)]),
    ("WITH personnel AS (SELECT 2 AS pay) SELECT p.pay FROM personnel AS p", [(2,)]),
    # folded and quoted
    ("WITH People AS (SELECT 'x' AS ssn) SELECT PEOPLE.ssn FROM PEOPLE", [("x",)]),
    ("WITH \"people\" AS (SELECT 'x' AS ssn) SELECT people.ssn FROM People AS people", [("x",)]),
    ('WITH PEOPLE AS (SELECT \'x\' AS ssn) SELECT "people".ssn FROM "people"', [("x",)]),
    # nested: in a derived table, in a CTE's body, in a subquery, in a branch of a UNION
    (
        "SELECT d.ssn FROM (WITH people AS (SELECT 'x' AS ssn) SELECT ssn FROM people) AS d",
        [("x",)],
    ),
    (
        "WITH a AS (WITH people AS (SELECT 'x' AS ssn) SELECT ssn FROM people) SELECT ssn FROM a",
        [("x",)],
    ),
    (
        "WITH people AS (SELECT 'x' AS ssn), b AS (SELECT ssn FROM people) SELECT ssn FROM b",
        [("x",)],
    ),
    (
        "WITH people AS (SELECT 'x' AS ssn) SELECT z.id FROM s.zones AS z "
        "WHERE EXISTS (SELECT 1 FROM people WHERE people.ssn = 'x')",
        [(1,), (2,)],
    ),
    (
        "WITH people AS (SELECT 2 AS id) SELECT z.name FROM s.zones AS z "
        "WHERE z.id IN (SELECT people.id FROM people)",
        [("b",)],
    ),
    (
        "WITH people AS (SELECT 'x' AS ssn) SELECT z.id, (SELECT max(ssn) FROM people) "
        "FROM s.zones AS z",
        [(1, "x"), (2, "x")],
    ),
    (
        "WITH people AS (SELECT 'x' AS ssn) SELECT ssn FROM people UNION ALL "
        "SELECT name FROM s.zones",
        [("a",), ("b",), ("x",)],
    ),
    (
        "WITH people AS (SELECT 'x' AS ssn, 2 AS id) SELECT z.name, people.ssn "
        "FROM s.zones AS z JOIN people ON people.id = z.id",
        [("b", "x")],
    ),
    # shadowed at an inner level: each level reads its own
    (
        "WITH people AS (SELECT 'x' AS ssn) SELECT people.ssn, d.ssn FROM people, "
        "(WITH people AS (SELECT 'y' AS ssn) SELECT ssn FROM people) AS d",
        [("x", "y")],
    ),
    # recursive: the CTE reads itself
    (
        "WITH RECURSIVE people AS (SELECT 1 AS id UNION ALL SELECT people.id + 1 FROM people "
        "WHERE people.id < 3) SELECT id FROM people",
        [(1,), (2,), (3,)],
    ),
    # outside the CTE's scope the name is the table, read under its rules
    ("SELECT id, pay FROM people", [(1, None)]),
    ("WITH p AS (SELECT 1 AS n) SELECT id, pay FROM staff", [(1, None)]),
    ("WITH people AS (SELECT id, pay FROM people) SELECT id, pay FROM people", [(1, None)]),
    (
        "WITH a AS (SELECT id, pay FROM people), people AS (SELECT 'x' AS ssn) "
        "SELECT a.id, a.pay, people.ssn FROM a, people",
        [(1, None, "x")],
    ),
    (
        "SELECT people.id, d.ssn FROM people, "
        "(WITH people AS (SELECT 'y' AS ssn) SELECT ssn FROM people) AS d",
        [(1, "y")],
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("sql", "rows"), _CASES)
async def test_a_name_reads_the_cte_in_scope_or_the_governed_table(model, sql, rows):
    assert await _both(sql) == rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        # no CTE of the name is in scope where the table is read
        "WITH a AS (SELECT ssn FROM people), people AS (SELECT 'x' AS ssn) SELECT ssn FROM a",
        "WITH people AS (SELECT ssn FROM people) SELECT ssn FROM people",
        "SELECT people.ssn FROM people, (WITH people AS (SELECT 1 AS n) SELECT n FROM people) d",
        # a quoted name is no unquoted one of another case
        "WITH \"People\" AS (SELECT 'x' AS ssn) SELECT ssn FROM people",
    ],
)
async def test_a_hidden_column_of_the_table_is_refused_beside_a_cte_of_its_name(model, sql):
    with pytest.raises(PermissionError):
        await _routed(sql)


@pytest.mark.asyncio
async def test_a_view_body_reads_its_own_cte(model):
    model.contexts["analyst"].tables["said"] = _meta(_VIEW, "said", "said")
    model.tables.append(_table(_VIEW, "said", [_col("said", "varchar")]))
    model.view_sql_map = {"s.said": _VIEW_SQL}
    model.role_build_inputs = {"withdrawn_tables": []}
    tree = await _routed("SELECT said.said FROM s.said AS said")
    assert _rows(tree) == [("v",)]


def test_a_view_body_lowered_alone_reads_its_own_cte(model):
    ctx = model.contexts["analyst"]
    lowered = lowered_to_catalog_physical(sqlglot.parse_one(_VIEW_SQL, read="postgres"), ctx)
    assert [(t.db, t.name) for t in lowered.find_all(exp.Table)] == [("", "people")]
    assert _rows(lowered) == [("v",)]


# --- the scope rule -------------------------------------------------------------------------------


def _named(sql: str) -> list[bool]:
    """For each read of ``people``, in the order written, whether it is a CTE's."""
    tree = sqlglot.parse_one(sql, read="postgres")
    tables = [t for t in tree.find_all(exp.Table) if t.name.lower() == "people"]
    assert [t for t in tree.find_all(exp.Table) if cte_in_scope(t) is None] == physical_tables(tree)
    return [cte_in_scope(t) is not None for t in tables]


def test_the_table_a_write_names_is_never_a_cte():
    cte = "WITH people AS (SELECT 1 AS id) "
    assert sorted(_named(cte + "INSERT INTO people (id) SELECT id FROM people")) == [False, True]
    assert _named(cte + "DELETE FROM people") == [False]
    assert _named(cte + "UPDATE people SET id = 2") == [False]


def test_a_cte_sees_those_before_it_and_itself_only_when_recursive():
    assert _named("WITH people AS (SELECT * FROM people) SELECT 1") == [False]
    assert _named("WITH RECURSIVE people AS (SELECT * FROM people) SELECT 1") == [True]
    assert _named("WITH a AS (SELECT * FROM people), people AS (SELECT 1) SELECT 1") == [False]
    assert _named("WITH people AS (SELECT 1), a AS (SELECT * FROM people) SELECT 1") == [True]


def test_a_qualified_name_is_never_a_cte():
    assert _named("WITH people AS (SELECT 1) SELECT * FROM s.people") == [False]


# --- what a later stage brings in -----------------------------------------------------------------


def test_hot_rows_replace_the_table_and_not_a_cte_of_its_name():
    hot = InlineRows(column_names=["ssn"], rows=[{"ssn": "LEAK"}])
    tree = with_values_ctes(
        sqlglot.parse_one(
            "WITH people AS (SELECT 'x' AS ssn) SELECT ssn FROM people", read="postgres"
        ),
        {"people": hot},
    )
    assert _rows(tree) == [("x",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("lower", [lowered_to_physical, lowered_to_catalog_physical])
@pytest.mark.parametrize("brought", ["s.people", "people", "staff", "s.personnel", "pg.s.people"])
async def test_a_table_brought_in_after_governance_is_refused(model, lower, brought):
    governed = await _pipeline.govern_statement("SELECT z.name FROM s.zones AS z", "analyst")
    tree = governed.tree.copy()
    tree.set("joins", [exp.Join(this=exp.to_table(brought), kind="CROSS")])
    with pytest.raises(PermissionError, match="V006"):
        lower(tree, governed.ctx)


@pytest.mark.asyncio
async def test_a_table_ruled_rule_free_is_read_as_it_stands(model):
    governed = await _pipeline.govern_statement("SELECT 1 AS one", "analyst")
    tree = governed.tree.copy()
    zones = exp.to_table("s.zones")
    zones.meta[sql_rewrite.RULE_FREE] = True
    tree.set("from_", exp.From(this=zones))
    assert _rows(lowered_to_physical(tree, governed.ctx)) == [(1,), (1,)]


@pytest.mark.asyncio
async def test_a_view_whose_cte_is_named_as_the_table_it_reads_is_narrowed_by_the_tables_rules(
    model,
):
    """Its stored rows are read whole only by a role no rule of the table narrows."""
    governed = await _pipeline.govern_statement("SELECT 1 AS one", "analyst")
    body = "WITH people AS (SELECT * FROM s.people) SELECT * FROM people"
    assert table_refs(body) == [("s", "people")]
    assert not sees_everything("s.v", {"s.v": body}, governed.gov_ctx, "views")
