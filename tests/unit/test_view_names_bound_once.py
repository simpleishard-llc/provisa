# Copyright (c) 2026 Kenneth Stott
# Canary: 4b7e19c3-82da-4f05-a6b1-93c5d07e2f48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each column a statement or a view's body names is bound once (REQ-039): a column published under
the name of another table's column, one read beside a relation of the same alias, and a field of a
structured column each answer the column the statement names. Read by rows on DuckDB and
PostgreSQL, and through a registered view as a SQL client reads it."""

# Requirements: REQ-039, REQ-040, REQ-2204

from __future__ import annotations

import uuid

import duckdb
import psycopg
import pytest
import sqlglot

import provisa.api.app as app_mod
from provisa.compiler import stage2
from provisa.compiler.name_binding import NameNotBound
from provisa.compiler.rls import PLAIN, MemberReads, as_rule
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.view_expand import VIEW_MARK
from provisa.fakes import digest
from provisa.security.masking import MaskingRule, MaskType
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_cte_shadows_table import _col, _meta, _routed, _table
from tests.unit.test_governed_sql_engine_internals import _state

pytestmark = pytest.mark.unit

#: ``dept.title`` is published as ``region`` and ``dept.region`` as ``label``: names ``emp`` has too.
_DDL = """
CREATE SCHEMA s;
CREATE TABLE s.dept(id INT, title VARCHAR, region VARCHAR, addr {addr});
CREATE TABLE s.emp(id INT, region VARCHAR, label VARCHAR, addr {addr});
INSERT INTO s.dept VALUES (1, 'D-title', 'D-region', {dept});
INSERT INTO s.emp VALUES (1, 'E-region', 'E-label', {emp});
"""


def _gov() -> GovernanceContext:
    gov = GovernanceContext(role_id="analyst")
    gov.table_map = {"s.emp": 1, "s.dept": 2}
    gov.all_columns = {
        1: [("id", "integer"), ("region", "varchar"), ("label", "varchar"), ("addr", "json")],
        2: [("id", "integer"), ("title", "varchar"), ("region", "varchar"), ("addr", "json")],
    }
    gov.visible_columns = {1: None, 2: None}
    gov.published = {2: {"label": "region"}}
    gov.published_name = {(2, "title"): "region", (2, "region"): "label"}
    return gov


@pytest.fixture(scope="module")
def on_duckdb():
    con = duckdb.connect()
    con.execute(
        _DDL.format(
            addr="STRUCT(city VARCHAR)", dept="{'city': 'D-city'}", emp="{'city': 'E-city'}"
        )
    )
    yield lambda sql: con.execute(
        sqlglot.transpile(sql, read="postgres", write="duckdb")[0]
    ).fetchall()
    con.close()


@pytest.fixture(scope="module")
def on_postgres(embedded_postgres):
    name = f"bound_{uuid.uuid4().hex[:8]}"
    at = f"host=127.0.0.1 port={embedded_postgres.port} user={ROLE} password={PASSWORD}"
    with psycopg.connect(f"{at} dbname=postgres", autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
    with psycopg.connect(f"{at} dbname={name}", autocommit=True) as con:
        con.execute("CREATE TYPE place AS (city VARCHAR)")
        con.execute(  # pyright: ignore[reportCallIssue]
            _DDL.format(addr="place", dept="ROW('D-city')", emp="ROW('E-city')")  # pyright: ignore[reportArgumentType]
        )
        yield lambda sql: con.execute(sql).fetchall()


@pytest.fixture(params=["on_duckdb", "on_postgres"])
def rows(request):
    return request.getfixturevalue(request.param)


_ANSWERS = [
    # a column renamed to its published name, read inside a table with a column of that name
    (
        "SELECT (SELECT title FROM s.emp e WHERE e.region IS NOT NULL LIMIT 1) AS a FROM s.dept x",
        [("D-title",)],
    ),
    ("SELECT x.id FROM s.dept x WHERE EXISTS (SELECT 1 FROM s.emp e WHERE title = e.region)", []),
    ("SELECT title FROM s.dept, s.emp WHERE emp.region IS NOT NULL", [("D-title",)]),
    # the nearer relation goes by the same alias
    (
        "SELECT (SELECT title FROM s.emp x WHERE x.region IS NOT NULL LIMIT 1) AS a, x.label "
        "FROM s.dept x",
        [("D-title", "D-region")],
    ),
    # a derived table sees the query around it, not the items beside it
    (
        "SELECT (SELECT q.a FROM s.emp x, (SELECT x.region AS a) q LIMIT 1) AS a FROM s.dept x",
        [("D-title",)],
    ),
    (
        "SELECT (SELECT q.a FROM s.emp e, (SELECT region AS a) q LIMIT 1) AS a FROM s.dept x",
        [("D-title",)],
    ),
    # a nearer derived table's or CTE's own column
    ("SELECT (SELECT title FROM (SELECT 'own' AS title) q) AS a FROM s.dept x", [("own",)]),
    (
        "WITH c AS (SELECT 'own' AS title) SELECT (SELECT title FROM c) AS a FROM s.dept x",
        [("own",)],
    ),
    (
        "SELECT (SELECT title FROM (SELECT 1 AS title) q(k)) AS a FROM s.dept x",
        [("D-title",)],
    ),
    (
        "SELECT (SELECT title FROM unnest(ARRAY['own']) AS title) AS a FROM s.dept x",
        [("own",)],
    ),
    # an ORDER BY key names an output first
    ("SELECT -id AS title FROM (SELECT 1 AS id) q ORDER BY title", [(-1,)]),
    # the column merged by an outer join is neither side's own
    (
        "SELECT region FROM s.emp e FULL JOIN s.dept x USING (region) ORDER BY region",
        [("D-title",), ("E-region",)],
    ),
    ("SELECT title FROM s.emp e FULL JOIN s.dept x USING (region)", [("D-title",), (None,)]),
]

_FIELDS = [
    ("SELECT x.addr.city FROM s.emp x", [("E-city",)]),
    ("SELECT x.addr.city FROM s.emp x WHERE x.addr IS NOT NULL", [("E-city",)]),
    ("SELECT (x.addr).city FROM s.emp x", [("E-city",)]),
    ("SELECT addr.city FROM s.emp x", [("E-city",)]),
    ("SELECT emp.addr.city FROM s.emp", [("E-city",)]),
    ("SELECT s.emp.addr.city FROM s.emp", [("E-city",)]),
    ("SELECT x.id FROM s.emp x WHERE x.addr.city = 'E-city'", [(1,)]),
    (
        "SELECT x.addr.city AS a, y.addr.city AS b FROM s.emp x JOIN s.dept y ON x.id = y.id",
        [("E-city", "D-city")],
    ),
    ("SELECT x.d.city FROM s.emp x(a, b, c, d)", [("E-city",)]),
    # a table's name is read before a column's
    (
        "SELECT (SELECT addr.region FROM s.emp x LIMIT 1) AS a FROM s.dept addr",
        [("D-title",)],
    ),
]


@pytest.mark.parametrize("sql, expected", _ANSWERS + _FIELDS)
@pytest.mark.parametrize("in_a_view", [False, True], ids=["statement", "view body"])
def test_each_name_answers_the_column_it_names(rows, sql, expected, in_a_view):
    said = f'SELECT * FROM ({sql}) AS "{VIEW_MARK}v"' if in_a_view else sql
    governed = stage2.apply_governance(sqlglot.parse_one(said, read="postgres"), _gov())
    assert sorted(rows(governed), key=repr) == sorted(expected, key=repr)


def _faked(gov: GovernanceContext) -> None:
    gov.masking_rules[(1, "region")] = (
        MaskingRule(MaskType.fake, fake="categories((a, b))"),
        "varchar",
    )
    stage2._bind_fakes(gov)


def _read_by_two_members(gov: GovernanceContext) -> None:
    gov.rls_rules = {1: as_rule("id = 1 OR id = 2")}
    gov.member_reads = {
        1: MemberReads(
            flags=(as_rule("id = 1"), as_rule("id = 2")),
            columns={name: ((PLAIN, None, kind),) * 2 for name, kind in gov.all_columns[1]},
        )
    }


@pytest.mark.parametrize("rule", [_faked, _read_by_two_members])
@pytest.mark.parametrize("engine", ["on_duckdb", "on_postgres"])
def test_a_field_is_read_through_a_table_with_its_own_rules(engine, rule, request, monkeypatch):
    monkeypatch.setattr(digest, "_key", b"k" * 32)
    gov = _gov()
    rule(gov)
    governed = stage2.apply_governance(
        sqlglot.parse_one("SELECT x.addr.city FROM s.emp x", read="postgres"), gov
    )
    assert request.getfixturevalue(engine)(governed) == [("E-city",)]


def test_two_items_of_one_name_in_one_from_are_refused():
    """As PostgreSQL refuses them (REQ-2204), whichever of them has the column."""
    with pytest.raises(NameNotBound, match=r"\[V006\] 'x' names more than one relation"):
        stage2.apply_governance(
            sqlglot.parse_one(
                "SELECT x.id, x.title FROM (SELECT 1 AS k) x, s.dept x", read="postgres"
            ),
            _gov(),
        )


def test_a_field_keeps_its_name_in_the_answer():
    governed = stage2.governed_tree(
        sqlglot.parse_one("SELECT x.addr.city FROM s.emp x", read="postgres"), _gov()
    )
    assert governed.named_selects == ["city"]


# --- through a registered view -------------------------------------------------------------------------

_DEPT, _EMP, _VIEW = 1, 2, 3
_TYPES = {"id": "integer", "addr": "json"}


@pytest.fixture
def model(monkeypatch):
    """``s.dept`` and ``s.emp`` as above, and a view ``s.said`` whose body a test gives."""
    st = _state(["*"])
    ctx = st.contexts["analyst"]
    ctx.tables = {n: _meta(i, n, n) for i, n in ((_DEPT, "dept"), (_EMP, "emp"), (_VIEW, "said"))}
    columns = {
        _DEPT: {"id": "id", "title": "region", "region": "label", "addr": "addr"},
        _EMP: {"id": "id", "region": "region", "label": "label", "addr": "addr"},
        _VIEW: {"a": "a"},
    }
    ctx.physical_to_sql = {(t, c): out for t, cs in columns.items() for c, out in cs.items()}
    st.tables = [
        _table(t, name, [_col(c, _TYPES.get(c, "varchar")) for c in columns[t]])
        for t, name in ((_DEPT, "dept"), (_EMP, "emp"), (_VIEW, "said"))
    ]
    st.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships"]
    st.role_build_inputs = {"withdrawn_tables": []}
    monkeypatch.setattr(app_mod, "state", st, raising=False)
    return st


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, expected",
    [
        (
            "SELECT (SELECT title FROM s.emp e WHERE e.region IS NOT NULL LIMIT 1) AS a "
            "FROM s.dept x",
            [("D-title",)],
        ),
        (
            "SELECT (SELECT title FROM s.emp x WHERE x.region IS NOT NULL LIMIT 1) AS a "
            "FROM s.dept x",
            [("D-title",)],
        ),
        ("SELECT x.addr.city AS a FROM s.emp x", [("E-city",)]),
    ],
)
async def test_a_registered_view_answers_the_column_its_body_names(model, body, expected):
    from provisa.transpiler import transpile as T

    model.view_sql_map = {"s.said": body}
    tree = await _routed("SELECT v.a FROM s.said AS v")
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("USE pg")
    con.execute(
        _DDL.format(
            addr="STRUCT(city VARCHAR)", dept="{'city': 'D-city'}", emp="{'city': 'E-city'}"
        )
    )
    con.execute("USE memory")
    written = T.written(T.duckdb_lowered(tree, generated=False), "duckdb")
    assert con.execute(written).fetchall() == expected
