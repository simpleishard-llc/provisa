# Copyright (c) 2026 Kenneth Stott
# Canary: b1c94e27-6a3d-4f58-9e02-7d5a81f3c640
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-039: a column form only DuckDB has is refused by name, in a statement and in a view's body;
PostgreSQL's own forms are answered."""

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import psycopg
import pytest
import sqlglot

import provisa.api.app as app_mod
from provisa.compiler.column_forms import column_forms
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.sql_types import JoinMeta
from provisa.compiler.sql_validator import READ
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile as T
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_cte_shadows_table import _col, _meta, _routed, _table
from tests.unit.test_governed_sql_engine_internals import _state
from tests.write_governance import grants_over

_PEOPLE, _ACCT, _VIEW, _KEPT = 1, 2, 3, 4
_JOIN = " FROM s.people c JOIN s.acct a ON c.pay = a.held_by"
_ONE = " FROM s.people c"
_PLAIN = " FROM s.kept c"


@pytest.fixture
def state(monkeypatch):
    """``people`` with ``pay`` masked, ``ssn`` hidden and ``name`` published as ``called``;
    ``acct`` with ``held_by`` hidden, which both ``pay`` and ``ssn`` are related to;
    ``kept`` with nothing hidden, which the role may write."""
    st = _state(["*"])
    ctx = st.contexts["analyst"]
    acct = _meta(_ACCT, "acct", "acct")
    ctx.tables = {
        "people": _meta(_PEOPLE, "people", "people"),
        "acct": acct,
        "said": _meta(_VIEW, "said", "said"),
        "kept": _meta(_KEPT, "kept", "kept"),
    }
    ctx.joins = {
        ("People", field): JoinMeta(
            source_column=key,
            target_column="held_by",
            source_column_type="varchar",
            target_column_type="varchar",
            target=acct,
            cardinality="many-to-one",
            registered=True,
        )
        for field, key in (("acct", "ssn"), ("acct2", "pay"))
    }
    ctx.physical_to_sql = {(_PEOPLE, "name"): "called"}
    name = {**_col("name", "varchar"), "alias": "called"}
    st.tables = [
        _table(
            _PEOPLE,
            "people",
            [_col("id"), name, _col("pay", "varchar"), _col("ssn", "varchar", "owner")],
        ),
        _table(_ACCT, "acct", [_col("id"), _col("held_by", "varchar", "owner")]),
        _table(_VIEW, "said", [_col("a", "varchar")]),
        {
            **_table(_KEPT, "kept", [_col("called", "varchar"), _col("pay", "varchar")]),
            "write_ops": ["insert", "update"],
            "write_returns_rows": True,
            "write_refused_forms": [],
            "write_grants": list(grants_over("analyst", ["called", "pay"]).values()),
        },
    ]
    masked = MaskingRule(mask_type=MaskType.constant, value="***")
    st.masking_rules = {(_PEOPLE, "analyst"): {"pay": (masked, "varchar")}}
    st.rls_contexts = {"analyst": RLSContext(rules={})}
    st.roles["analyst"]["capabilities"] = ["usage", "write", "full_results"]
    st.role_build_inputs = {"withdrawn_tables": []}
    monkeypatch.setattr(app_mod, "state", st, raising=False)
    return st


def _engine(mark: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    for schema in ("pg.s", "s"):
        con.execute(f"CREATE SCHEMA {schema}")
        con.execute(f"CREATE TABLE {schema}.people(id INT, name VARCHAR, pay VARCHAR, ssn VARCHAR)")
        con.execute(f"INSERT INTO {schema}.people VALUES (1, 'ann', 'P{mark}', 'S{mark}')")
        con.execute(f"CREATE TABLE {schema}.acct(id INT, held_by VARCHAR)")
        con.execute(f"INSERT INTO {schema}.acct VALUES (7, 'P{mark}'), (17, 'S{mark}')")
    return con


async def _answers(sql: str) -> tuple[list[str], list[tuple]]:
    """The columns and rows of ``sql``: the same by both of the pipeline's ways to a source, and
    whatever the columns the role is not served hold."""
    governed = await _pipeline.govern_statement(sql, "analyst")
    direct = lowered_to_physical(governed.tree.copy(), governed.ctx)
    answers = []
    for tree in (await _routed(sql), direct):
        written = T.written(T.duckdb_lowered(tree, generated=False), "duckdb")
        for mark in ("A1", "B22"):
            cur = _engine(mark).execute(written)
            answers.append(([d[0] for d in cur.description], cur.fetchall()))
    assert all(answer == answers[0] for answer in answers), answers
    return answers[0]


#: Each form as a select list's item, and the name its refusal gives it.
_FORMS = {
    "COLUMNS(*)": "COLUMNS(..)",
    "COLUMNS('a')": "COLUMNS(..)",
    "\"columns\"('a')": "COLUMNS(..)",
    "c.COLUMNS('a')": "COLUMNS(..)",
    "c.\"columns\"('a')": "COLUMNS(..)",
    "s.c.columns('a')": "COLUMNS(..)",
    "c.\"columns\"('a') FILTER (WHERE true)": "COLUMNS(..)",
    "COLUMNS(c.*)": "COLUMNS(..)",
    "COLUMNS(* EXCLUDE (pay))": "COLUMNS(..)",
    "COLUMNS(['pay'])": "COLUMNS(..)",
    "COLUMNS(n -> n = 'pay')": "COLUMNS(..)",
    "max(COLUMNS('a'))": "COLUMNS(..)",
    "coalesce(*COLUMNS('a'))": "COLUMNS(..)",
    "COLUMNS('a')::text || '!'": "COLUMNS(..)",
    "list_transform([1], x -> COLUMNS('a'))": "COLUMNS(..)",
    "* LIKE 'p%'": "* with LIKE",
    "* NOT LIKE 'p%'": "* with LIKE",
    "* LIKE 'p%' ESCAPE '!'": "* with LIKE",
    "* ~~ 'p%'": "* with LIKE",
    "c.* LIKE 'p%'": "* with LIKE",
    "(c.*) LIKE 'p%'": "* with LIKE",
    "* EXCLUDE (pay) LIKE 'p%'": "* with LIKE",
    "* ILIKE 'P%'": "* with ILIKE",
    "* NOT ILIKE 'P%'": "* with ILIKE",
    "* ~~* 'P%'": "* with ILIKE",
    "c.* ILIKE 'P%'": "* with ILIKE",
    "* SIMILAR TO 'p.*'": "* with SIMILAR TO",
    "* NOT SIMILAR TO 'p.*'": "* with SIMILAR TO",
    "c.* SIMILAR TO 'p.*'": "* with SIMILAR TO",
    "* GLOB 'p*'": "* with GLOB",
    "* NOT GLOB 'p*'": "* with GLOB",
    "c.* GLOB 'p*'": "* with GLOB",
    "* ~ 'p'": "* with a regular expression",
    "* !~ 'p'": "* with a regular expression",
    "* ~* 'P'": "* with a regular expression",
    "c.* ~ 'p'": "* with a regular expression",
    "regexp_full_match(*, 'pay')": "* with a regular expression",
    "regexp_matches(*, 'p', 'i')": "* outside a select list",
    "like_escape(*, 'p%', '!')": "* outside a select list",
    "\"~~\"(*, 'p%')": "* outside a select list",
    "(*)": "(*)",
    "((*))": "(*)",
    "(* EXCLUDE (pay))": "(*)",
    "* AS z": "* AS a name",
    "* EXCLUDE (pay) AS z": "* AS a name",
    "DISTINCT ON (*) c.pay": "* outside a select list",
    "*::text": "* outside a select list",
    "[*]": "* outside a select list",
    "sum(1) OVER (PARTITION BY *)": "* outside a select list",
    "ROW(*)": "ROW(*)",
    "row(1, *)": "ROW(*)",
    "to_json(ROW(*))": "ROW(*)",
    "array_agg(c.pay ORDER BY *)": "ORDER BY *",
    "sum(1) OVER (ORDER BY * DESC)": "ORDER BY *",
}


async def _refused(sql: str) -> str:
    with pytest.raises(PermissionError) as refused:
        await _pipeline.govern_statement(sql, "analyst")
    return str(refused.value)


def _said(*forms: str) -> str:
    return "; ".join(
        f"[V006] {form} is not PostgreSQL and is not served; name the columns" for form in forms
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _FORMS)
@pytest.mark.parametrize("read", [_JOIN, _ONE, _PLAIN], ids=["joined", "alone", "nothing hidden"])
async def test_a_form_is_refused_by_name(state, read, item):
    assert await _refused(f"SELECT {item}{read}") == _said(_FORMS[item])


_PLACES = [
    "SELECT c.pay FROM s.kept c ORDER BY *",
    "SELECT c.pay FROM s.kept c ORDER BY * DESC NULLS LAST",
    "SELECT q.* FROM (SELECT c.pay FROM s.kept c ORDER BY * LIMIT 1) q",
    "SELECT q.* FROM (SELECT COLUMNS(*) FROM s.kept c) q",
    "WITH q AS (SELECT COLUMNS(*) FROM s.kept) SELECT * FROM q",
    "SELECT count(*) FROM s.kept c GROUP BY *",
    "WITH q AS (SELECT * FROM s.kept) SELECT COLUMNS(*) FROM q",
    "SELECT pay FROM s.kept UNION ALL SELECT COLUMNS('pay') FROM s.kept",
    "SELECT c.pay FROM s.kept c WHERE COLUMNS('pay') = 'x'",
    "SELECT c.pay FROM s.kept c ORDER BY COLUMNS('pay')",
    "SELECT count(*) FROM s.kept c GROUP BY COLUMNS('pay')",
    "SELECT count(*) FROM s.kept c HAVING max(COLUMNS('pay')) > 'a'",
    "SELECT DISTINCT ON (COLUMNS('pay')) c.pay FROM s.kept c",
    "SELECT c.pay FROM s.kept c WHERE EXISTS (SELECT 1 FROM s.kept k WHERE k.COLUMNS('pay') = c.pay)",
    "SELECT q.* FROM s.kept c CROSS JOIN LATERAL (SELECT c.COLUMNS('pay')) q",
    "SELECT c.pay FROM s.kept c JOIN s.kept k ON c.COLUMNS('pay') = k.pay",
    "SELECT COLUMNS(*) FROM (VALUES (1, 2)) v(a, b)",
    "SELECT COLUMNS(*) FROM no_such_table",
    "INSERT INTO s.kept (called, pay) SELECT COLUMNS(*) FROM s.kept",
    "INSERT INTO s.kept (called, pay) VALUES ('a', 'b') RETURNING COLUMNS('pay')",
    "UPDATE s.kept SET pay = 'z' RETURNING * LIKE 'p%'",
    "UPDATE s.kept SET pay = 'z' WHERE COLUMNS('called') = 'x'",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", _PLACES)
async def test_a_form_is_refused_wherever_it_stands(state, sql):
    named = {
        "ORDER BY *": "ORDER BY *",
        "* LIKE": "* with LIKE",
        "GROUP BY *": "* outside a select list",
        "COLUMNS(": "COLUMNS(..)",
    }
    assert await _refused(sql) == _said(next(form for text, form in named.items() if text in sql))


@pytest.mark.asyncio
async def test_each_form_is_named_once(state):
    said = await _refused("SELECT (*), (*), COLUMNS('a') FROM s.kept ORDER BY *")
    named = [
        part.removeprefix("[V006] ").partition(" is not")[0]
        for part in said.split("; ")
        if "[" in part
    ]
    assert sorted(named) == ["(*)", "COLUMNS(..)", "ORDER BY *"]


@pytest.mark.asyncio
async def test_a_refusal_shows_nothing_of_the_rules(state):
    state.rls_contexts = {"analyst": RLSContext(rules={_PEOPLE: "ssn <> 'ruled'"})}
    said = await _refused(f"SELECT COLUMNS((SELECT max(called) FROM s.people)){_JOIN}")
    assert said == _said("COLUMNS(..)")


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _FORMS)
async def test_a_view_that_holds_a_form_is_refused_when_read(state, item):
    state.view_sql_map = {"s.said": f"SELECT 'x' AS a FROM (SELECT {item}{_ONE}) q"}
    assert await _refused("SELECT v.a FROM s.said v") == _said(_FORMS[item])
    # What reads no such view is answered beside it.
    assert await _answers("SELECT c.id FROM s.people c") == (["id"], [(1,)])


@pytest.mark.asyncio
async def test_a_view_read_through_another_is_refused(state):
    state.contexts["analyst"].tables["over"] = _meta(5, "over", "over")
    state.tables.append(_table(5, "over", [_col("a", "varchar")]))
    state.view_sql_map = {
        "s.said": "SELECT max(COLUMNS('called')) AS a FROM s.people",
        "s.over": "SELECT v.a FROM s.said v",
    }
    assert await _refused("SELECT o.a FROM s.over o") == _said("COLUMNS(..)")


@pytest.mark.parametrize("item", _FORMS)
@pytest.mark.asyncio
async def test_a_view_that_holds_a_form_is_not_saved(item):
    from provisa.api.admin._table_ops import write_out_pivots

    given = SimpleNamespace(view_sql=f"SELECT {item} FROM s.people c", table_name="said")
    result = await write_out_pivots(None, given)  # no pool: refused before the model is read
    assert result is not None and not result.success
    assert result.message == (
        f"View 'said' was not saved. {_FORMS[item]} is not PostgreSQL and is not served;"
        " name the columns"
    )


@pytest.mark.asyncio
async def test_a_view_of_postgresqls_forms_is_saved():
    from provisa.api.admin._table_ops import write_out_pivots

    given = SimpleNamespace(view_sql="SELECT c.*, count(*) OVER () AS n FROM s.people c")
    assert await write_out_pivots(None, given) is None


def test_a_configuration_whose_view_holds_a_form_loads():
    from tests.unit.test_pivot_rewrite import _config

    from provisa.core.config_loader import _expand_view_metrics

    held = "SELECT COLUMNS('^a') FROM entities.customer__values"
    config = _config(held)
    _expand_view_metrics(config)
    assert config.tables[1].view_sql == held


_PERSON = (["id", "called", "pay"], [(1, "ann", "***")])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "answer"),
    [
        (f"SELECT *{_ONE}", _PERSON),
        (f"SELECT c.*{_ONE}", _PERSON),
        (f"SELECT *{_JOIN}", (["id", "called", "pay", "id"], [(1, "ann", "***", 7)])),
        (f"SELECT count(*) AS n{_JOIN}", (["n"], [(1,)])),
        (
            f"SELECT count(*) + 1 AS n{_ONE} HAVING (count(*)) > 0 ORDER BY count(*)",
            (["n"], [(2,)]),
        ),
        (f"SELECT count(*)::text LIKE '1%' AS b{_ONE}", (["b"], [(True,)])),
        (f"SELECT c.id * 2 AS n{_ONE} ORDER BY c.id * 2", (["n"], [(2,)])),
        (f"SELECT c.called LIKE 'a%' AS b{_ONE}", (["b"], [(True,)])),
        (f"SELECT * EXCLUDE (id){_ONE}", (["called", "pay"], [("ann", "***")])),
        (f"SELECT * REPLACE (2 AS id){_ONE}", (["id", "called", "pay"], [(2, "ann", "***")])),
        (f"SELECT * RENAME (id AS k){_ONE}", (["k", "called", "pay"], [(1, "ann", "***")])),
        ("WITH columns(a) AS (SELECT 1) SELECT columns.a FROM columns", (["a"], [(1,)])),
        ("SELECT columns.columns FROM (SELECT 1 AS columns) columns", (["columns"], [(1,)])),
    ],
)
async def test_postgresqls_forms_and_a_star_that_leaves_columns_out_are_answered(
    state, sql, answer
):
    assert await _answers(sql) == answer


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ROW(t.*), to_json(t.*), count(t.*), (t.*) FROM t",
        "SELECT (t.addr).*, (t).* FROM t ORDER BY t.*",
        "SELECT rank(*) OVER (ORDER BY a) FROM t",
        'SELECT pg_catalog."count"(*), "count"(*) FROM t',
        'SELECT pg_catalog."count"(*) FILTER (WHERE a > 1) FROM t',
        "INSERT INTO t (a) VALUES (1) RETURNING *",
        "SELECT column_name FROM information_schema.columns",
        "SELECT * FROM s.columns('a')",
        "SELECT t.columns, columns.* FROM t JOIN columns USING (id)",
        "INSERT INTO columns (a) VALUES (1)",
    ],
)
def test_what_postgresql_reads_holds_no_form(sql):
    assert column_forms(sqlglot.parse_one(sql, read=READ)) == []


@pytest.fixture
def with_fields(state, embedded_postgres):
    """``people`` with two columns of fields, on PostgreSQL, which alone reads ``(c.addr).*``:
    ``addr``, which the role is served, and ``home``. What a statement answers there."""
    state.tables[0]["columns"] += [_col("addr", "json"), _col("home", "json", "owner")]
    state.tables[2]["columns"] = [_col("city", "varchar"), _col("zone", "varchar")]
    at = f"host=127.0.0.1 port={embedded_postgres.port} user={ROLE} password={PASSWORD}"

    async def answers(sql: str) -> list[tuple]:
        governed = await _pipeline.govern_statement(sql, "analyst")
        text = T.written(lowered_to_physical(governed.tree.copy(), governed.ctx), "postgres")
        with psycopg.connect(f"{at} dbname=postgres") as con:  # never committed
            con.execute("CREATE SCHEMA s")
            con.execute("CREATE TYPE s.place AS (city text, zone text)")
            con.execute(
                "CREATE TABLE s.people(id int, name text, pay text, ssn text,"
                " addr s.place, home s.place)"
            )
            con.execute(
                "INSERT INTO s.people VALUES"
                " (1, 'ann', 'P', 'S', ROW('oslo', 'n'), ROW('HOME', 'HOME'))"
            )
            con.execute("CREATE TABLE s.acct(id int, held_by text)")
            con.execute("INSERT INTO s.acct VALUES (7, 'P')")
            rows = con.execute(text).fetchall()
            con.rollback()
        return rows

    return answers


@pytest.mark.asyncio
@pytest.mark.parametrize("star", ["(c.addr).*", "c.addr.*"])
@pytest.mark.parametrize("join", ["", _JOIN.removeprefix(" FROM s.people c")], ids=["one", "two"])
async def test_the_fields_of_a_served_column_are_read(with_fields, join, star):
    assert await with_fields(f"SELECT {star} FROM s.people c{join}") == [("oslo", "n")]


@pytest.mark.asyncio
@pytest.mark.parametrize("star", ["(x.addr).*", "x.addr.*"])
async def test_a_views_body_reads_the_fields_of_a_served_column(state, with_fields, star):
    state.view_sql_map = {"s.said": f"SELECT {star} FROM s.people x WHERE ssn IS NOT NULL"}
    assert await with_fields("SELECT v.city FROM s.said v") == [("oslo",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("star", ["(x.home).*", "x.home.*"])
@pytest.mark.parametrize("read", ["v.city", "*"])
async def test_a_views_body_shows_no_field_of_a_column_not_served(state, with_fields, read, star):
    state.view_sql_map = {"s.said": f"SELECT {star} FROM s.people x WHERE ssn IS NOT NULL"}
    with pytest.raises(PermissionError, match=r"\[V003\]"):
        await with_fields(f"SELECT {read} FROM s.said v")
