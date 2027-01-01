# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5d0e7a3c-92b4-4c61-8f1d-3b6a90c7e254
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A keyword of a statement is the keyword on the source it runs on, whatever its table's columns
are named (REQ-039): PostgreSQL reads ``current_date`` as the date, never as a stored column."""

# Requirements: REQ-039

from __future__ import annotations

import datetime
import re
import sqlite3

import duckdb
import pytest
import sqlglot

from provisa.compiler.rls import RLSContext
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.keyword_calls import DUCKDB_MACROS_OF_KEYWORDS
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.unit import test_write_reads_governed as governed
from tests.unit.test_write_reads_governed import _TABLE_ID, _shop, pg  # noqa: F401

_CLOCKS = {
    "current_date": datetime.date,
    "current_time": datetime.time,
    "current_timestamp": datetime.datetime,
    "localtime": datetime.time,
    "localtimestamp": datetime.datetime,
}
_NAMES = {**_CLOCKS, "current_user": str, "session_user": str, "current_catalog": str}
#: What a statement writes, and the type of its value. A call of a DuckDB macro is a keyword too.
_SAID = {
    **_NAMES,
    "now()": datetime.datetime,
    "current_timestamp(3)": datetime.datetime,
    "current_schema": str,
    "statement_timestamp()": datetime.datetime,
    "pg_postmaster_start_time()": datetime.datetime,
    "pg_conf_load_time()": datetime.datetime,
    "ago(CAST('1 day' AS interval))": datetime.datetime,
    "pg_catalog.pg_postmaster_start_time()": datetime.datetime,
    "main.ago(CAST('1 day' AS interval))": datetime.datetime,
    "(CAST('1 day' AS interval)).ago()": datetime.datetime,
    "user()": str,
    "main.user()": str,
    "MAIN.user()": str,
    "system.user()": str,
    "system.main.user()": str,
    "system.pg_catalog.pg_conf_load_time()": datetime.datetime,
    '"user"()': str,
}
#: The columns: every word above, and the two PostgreSQL's names sqlglot reads as columns.
_COLUMNS = [*_NAMES, "current_schema", "user", "current_role"]


def _table(con) -> None:
    named = ", ".join(f'"{name}" varchar' for name in _COLUMNS)
    con.execute(f"CREATE TABLE t (id integer PRIMARY KEY, note varchar, {named})")
    values = ", ".join(["'stored'"] * len(_COLUMNS))
    con.execute(f"INSERT INTO t VALUES (1, 'n', {values})")


@pytest.fixture
def con():
    with duckdb.connect() as con:
        _table(con)
        yield con


def _every_render(sql: str) -> list[str]:
    """``sql`` as each writer of a DuckDB statement writes it: the last has only the generator,
    which has no form of a function DuckDB lacks."""
    lowered = [
        transpile(sql, "duckdb", generated=False),
        transpile_to_duckdb(sql, generated=False),
    ]
    if "statement_timestamp()" in sql:
        return lowered
    return [*lowered, sqlglot.parse_one(sql, read="postgres").sql(dialect="duckdb")]


@pytest.mark.parametrize("said,kind", list(_SAID.items()), ids=list(_SAID))
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT {k} FROM t",
        "SELECT q FROM (SELECT {k} AS q FROM t) AS s",
        "SELECT (SELECT {k}) FROM t",
        "UPDATE t SET note = 'x' RETURNING {k}",
        "UPDATE t SET note = 'x' RETURNING {k} AS q",
        "DELETE FROM t RETURNING {k}",
        "INSERT INTO t (id, note) VALUES (2, 'x') RETURNING {k}",
        "INSERT INTO t (id, note) VALUES (1, 'x') ON CONFLICT (id) DO UPDATE SET note = 'y' "
        "RETURNING {k}",
    ],
)
def test_a_keyword_is_its_value_on_duckdb(con, sql, said, kind):
    for written in _every_render(sql.replace("{k}", said)):
        con.execute("BEGIN")
        ((value,),) = con.execute(written).fetchall()
        con.execute("ROLLBACK")
        assert type(value) is kind and value != "stored", written


@pytest.mark.parametrize("said", list(_SAID))
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE t SET note = 'x' WHERE CAST({k} AS text) = 'stored'",
        "UPDATE t SET note = CASE WHEN CAST({k} AS text) = 'stored' THEN 'x' ELSE 'n' END",
        "DELETE FROM t WHERE CAST({k} AS text) = 'stored'",
        ("INSERT INTO t (id, note) SELECT id + 1, 'x' FROM t WHERE CAST({k} AS text) = 'stored'"),
        (
            "INSERT INTO t (id, note) VALUES (1, 'z') ON CONFLICT (id) DO UPDATE SET note = 'x' "
            "WHERE CAST({k} AS text) = 'stored'"
        ),
        (
            "MERGE INTO t USING (SELECT 1 AS key) AS s ON t.id = s.key "
            "WHEN MATCHED AND CAST({k} AS text) = 'stored' THEN UPDATE SET note = 'x'"
        ),
        (
            "MERGE INTO t USING (SELECT 1 AS key) AS s "
            "ON t.id = s.key AND CAST({k} AS text) = 'stored' "
            "WHEN MATCHED THEN UPDATE SET note = 'x'"
        ),
    ],
)
def test_a_write_finds_no_row_by_a_stored_column_of_a_keywords_name(con, sql, said):
    for written in _every_render(sql.replace("{k}", said)):
        con.execute("BEGIN")
        con.execute(written)
        rows = con.execute("SELECT note FROM t").fetchall()
        con.execute("ROLLBACK")
        assert rows == [("n",)], written


@pytest.mark.parametrize("name", list(_NAMES))
def test_an_unnamed_keyword_is_named_as_postgresql_names_it(con, name):
    for written in _every_render(f'SELECT s."{name}" AS q FROM (SELECT {name} FROM t) AS s'):
        ((value,),) = con.execute(written).fetchall()
        assert type(value) is _NAMES[name], written
    for written in _every_render(f"UPDATE t SET note = 'x' RETURNING id, {name}"):
        assert [d[0] for d in con.execute(written).description] == ["id", name]


@pytest.mark.parametrize("name", _COLUMNS)
def test_a_quoted_or_qualified_name_is_the_column(con, name):
    for written in _every_render(f'SELECT "{name}", t."{name}" FROM t'):
        assert con.execute(written).fetchall() == [("stored", "stored")]


def test_every_duckdb_macro_that_says_a_keyword_is_written_out():
    """DuckDB reads a macro's body where it is called, a bare keyword in it as a column there."""
    words = re.compile(r"(?<![.\w])(current_\w+|localtime\w*|session_user|user)\b(?!\s*\()", re.I)
    with duckdb.connect() as con:
        macros = con.execute(
            "SELECT function_name, macro_definition FROM duckdb_functions() "
            "WHERE macro_definition IS NOT NULL"
        ).fetchall()
    assert len(macros) > 100
    assert {name for name, body in macros if words.search(body)} == set(DUCKDB_MACROS_OF_KEYWORDS)


#: A source's own macros of those names, each a call of one and its answer for the row of id 1.
_OWN = {
    "user": ("CREATE MACRO shop.user() AS 'mine'", "shop.user()", "mine"),
    "ago": ("CREATE MACRO shop.ago(x) AS x * 2", "shop.ago(id)", 2),
    "pg_postmaster_start_time": (
        "CREATE MACRO shop.pg_postmaster_start_time() AS 'began'",
        "shop.pg_postmaster_start_time()",
        "began",
    ),
    "pg_conf_load_time": (
        "CREATE MACRO shop.pg_conf_load_time() AS 'loaded'",
        "shop.pg_conf_load_time()",
        "loaded",
    ),
}


def test_every_macro_written_out_is_tried_as_a_sources_own():
    assert set(_OWN) == set(DUCKDB_MACROS_OF_KEYWORDS)


@pytest.mark.parametrize("create,call,answer", list(_OWN.values()), ids=list(_OWN))
@pytest.mark.parametrize("catalog", ["", "memory.", '"memory".'])
def test_a_sources_own_macro_is_its_own(con, create, call, answer, catalog):
    con.execute("CREATE SCHEMA shop")
    con.execute(create)
    for written in _every_render(f"SELECT {catalog}{call} AS q FROM t"):
        assert con.execute(written).fetchall() == [(answer,)], written


# --- the engines beside DuckDB


@pytest.mark.parametrize("name", [*_NAMES, "now()"])
def test_sqlite_reads_no_column_for_a_keyword(name):
    """SQLite reserves three of the words. It has no other: a call of one names no column."""
    with sqlite3.connect(":memory:") as con:
        _table(con)
        written = transpile(f"SELECT {name} AS q FROM t", "sqlite", generated=False)
        try:
            ((value,),) = con.execute(written).fetchall()
        except sqlite3.OperationalError as refused:
            assert "no such function" in str(refused)
            assert name not in ("current_date", "current_time", "current_timestamp", "now()")
        else:
            assert value != "stored"


@pytest.mark.parametrize(
    "dialect,name,written",
    [
        ("bigquery", "current_date", "CURRENT_DATE()"),
        ("spark", "current_date", "CURRENT_DATE()"),
        ("databricks", "current_date", "CURRENT_DATE()"),
        ("databricks", "localtimestamp", "LOCALTIMESTAMP()"),
        ("databricks", "session_user", "SESSION_USER()"),
        ("snowflake", "current_date", "CURRENT_DATE()"),
        ("snowflake", "localtimestamp", "CURRENT_TIMESTAMP()"),
        ("oracle", "current_timestamp", "CURRENT_TIMESTAMP(6)"),
        ("oracle", "localtimestamp", "LOCALTIMESTAMP(6)"),
        ("oracle", "current_date", "TRUNC(CURRENT_TIMESTAMP(6))"),
        ("trino", "session_user", "SESSION_USER()"),
        ("tsql", "current_catalog", "CURRENT_CATALOG()"),
        ("mysql", "current_catalog", "CURRENT_CATALOG()"),
        ("clickhouse", "localtimestamp", "LOCALTIMESTAMP()"),
        # Reserved there, or a keyword of the engine's own grammar.
        ("trino", "current_date", "CURRENT_DATE"),
        ("mysql", "current_date", "CURRENT_DATE"),
        ("tsql", "session_user", "SESSION_USER"),
        ("postgres", "current_catalog", "CURRENT_CATALOG"),
        ("exasol", "current_date", "CURRENT_DATE"),
    ],
)
def test_an_engine_that_reads_a_bare_word_as_a_column_is_given_a_call(dialect, name, written):
    said = transpile(f"DELETE FROM t WHERE a = {name}", dialect, generated=False)
    assert said.endswith(f" = {written}")


def test_a_word_written_as_a_call_keeps_its_name():
    said = transpile("SELECT id, current_date FROM t", "bigquery", generated=False)
    assert said == "SELECT id, CURRENT_DATE() AS `current_date` FROM t"


# --- through the pipeline: the column hidden from a role, and masked for one

_WHAT = [*_NAMES, "now()", "pg_postmaster_start_time()", "pg_conf_load_time()", "user()"]
_STATEMENTS = [
    "SELECT id, CAST({k} AS text) = '11' AS q FROM shop.item",
    "SELECT id FROM shop.item WHERE CAST({k} AS text) = '11'",
    "UPDATE shop.item SET note = CASE WHEN CAST({k} AS text) = '11' THEN 'hit' ELSE 'no' END "
    "WHERE id = 1 RETURNING id, note",
    "UPDATE shop.item SET note = 'x' WHERE CAST({k} AS text) = '11' RETURNING id",
    "UPDATE shop.item SET note = 'x' WHERE id = 1 RETURNING id, CAST({k} AS text) = '11' AS q",
    "DELETE FROM shop.item WHERE CAST({k} AS text) = '11' RETURNING id",
    "INSERT INTO shop.item (id, note) SELECT id + 10, 'x' FROM shop.item "
    "WHERE CAST({k} AS text) = '11'",
    "INSERT INTO shop.item (id, note) VALUES (1, 'z') ON CONFLICT (id) DO UPDATE SET note = 'x' "
    "WHERE CAST({k} AS text) = '11'",
    "MERGE INTO shop.item AS i USING (SELECT 1 AS key) AS s ON i.id = s.key "
    "WHEN MATCHED AND CAST({k} AS text) = '11' THEN UPDATE SET note = 'x'",
]


@pytest.fixture
def shop(embedded_postgres, pg, tmp_path, bind_org, monkeypatch):  # noqa: F811
    monkeypatch.setattr(governed, "_ITEM", {**governed._ITEM, **dict.fromkeys(_COLUMNS)})
    hidden = {role: {*names, *_COLUMNS} for role, names in governed._HIDDEN.items()}
    monkeypatch.setattr(governed, "_HIDDEN", {**hidden, "masked": set()})
    return _shop("duckdb", [], embedded_postgres, pg, tmp_path, bind_org, monkeypatch)


@pytest.fixture
def unregistered(embedded_postgres, pg, tmp_path, bind_org, monkeypatch):  # noqa: F811
    """:func:`shop`, none of the keyword-named columns its table holds registered."""
    return _shop("duckdb", [], embedded_postgres, pg, tmp_path, bind_org, monkeypatch)


def _command(state, name: str, role: str) -> dict:
    table = next(t for t in state.contexts[role].tables.values() if t.table_id == _TABLE_ID)
    return {
        "name": name,
        "source_id": table.source_id,
        "schema_name": "shop",
        "function_name": name,
        "kind": "query",
        "domain_id": table.domain_id,
        "visible_to": [role],
        "arguments": [],
        "output_columns": [],
    }


async def _outcome(
    shop,
    path: str,
    sql: str,
    role: str,
    stored: str,
    rule: str | None,
    macros: tuple[str, ...] = (),
    registered: str | None = None,
):
    """What ``sql`` answers, or the kind of its refusal, and the rows after it, over a table whose
    keyword-named columns hold ``stored``, in a file with ``macros`` of its own, the one named
    ``registered`` a query command of the role's (REQ-870)."""
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    with duckdb.connect(path) as con:
        for statement in (*governed._CREATE, *macros):
            con.execute(statement)
        for name in _COLUMNS:
            con.execute(f'ALTER TABLE shop.item ADD COLUMN "{name}" varchar')
            con.execute(f"UPDATE shop.item SET \"{name}\" = '{stored}'")
    async with shop.served() as state:
        mask = MaskingRule(MaskType.constant, value="M")
        state.masking_rules[(_TABLE_ID, "masked")].update(
            {name: (mask, "varchar") for name in _COLUMNS}
        )
        if registered is not None:
            state.tracked_functions = {registered: _command(state, registered, role)}
            held = state.roles[role]
            capabilities = [*held["capabilities"], "command_execution"]
            state.roles = {**state.roles, role: {**held, "capabilities": capabilities}}
        if rule is not None:
            state.rls_contexts[role] = RLSContext(rules={_TABLE_ID: rule})
        try:
            done = await _execute_plan(await _govern_and_route(sql, role), state)
            told = sorted(tuple(r) for r in done.rows)
        except Exception as refused:  # what is compared is that both tables are told the same
            told = f"{type(refused).__name__}: {refused}"
    with duckdb.connect(path, read_only=True) as con:
        rows = con.execute("SELECT id, title, region, note FROM shop.item ORDER BY id").fetchall()
    return told, rows


@pytest.mark.parametrize("role", ["reader", "masked"])
@pytest.mark.parametrize("sql", _STATEMENTS)
async def test_no_role_learns_a_stored_column_by_a_keyword(shop, tmp_path, sql, role):
    path = str(tmp_path / "rows.duckdb")
    answered = 0
    for said in [*_WHAT, "user", "current_role"]:
        asked = sql.replace("{k}", said)
        one = await _outcome(shop, path, asked, role, "11", None)
        assert one == await _outcome(shop, path, asked, role, "12", None), asked
        answered += not isinstance(one[0], str)
        assert said not in _NAMES or not isinstance(one[0], str), (asked, one[0])
    assert answered >= len(_NAMES)


@pytest.mark.parametrize("sql", _STATEMENTS)
async def test_no_role_learns_a_stored_column_the_model_does_not_know(unregistered, tmp_path, sql):
    path = str(tmp_path / "rows.duckdb")
    for said in ["user", "current_role", *_WHAT]:
        asked = sql.replace("{k}", said)
        one = await _outcome(unregistered, path, asked, "reader", "11", None)
        assert one == await _outcome(unregistered, path, asked, "reader", "12", None), asked


@pytest.mark.parametrize("said", ["current_date", "current_user", "now()"])
@pytest.mark.parametrize(
    "sql", ["SELECT id FROM shop.item", "UPDATE shop.item SET note = 'x' RETURNING id"]
)
async def test_a_row_rule_reads_the_keyword(shop, tmp_path, sql, said):
    path = str(tmp_path / "rows.duckdb")
    rule = f"CAST({said} AS text) <> '11'"
    told, _ = await _outcome(shop, path, sql, "reader", "11", rule)
    assert told == [(1,), (2,), (3,)]


@pytest.mark.parametrize("create,call,answer", list(_OWN.values()), ids=list(_OWN))
async def test_a_select_calls_a_sources_own_macro(shop, tmp_path, create, call, answer):
    path = str(tmp_path / "rows.duckdb")
    sql = f"SELECT {call} AS q FROM shop.item WHERE id = 1"
    name = call.removeprefix("shop.").partition("(")[0]
    told, _ = await _outcome(shop, path, sql, "reader", "11", None, (create,), name)
    assert told == [(answer,)]


@pytest.mark.parametrize("create,call,answer", list(_OWN.values()), ids=list(_OWN))
async def test_a_select_calls_no_macro_not_registered(shop, tmp_path, create, call, answer):
    path = str(tmp_path / "rows.duckdb")
    sql = f"SELECT {call} AS q FROM shop.item WHERE id = 1"
    told, _ = await _outcome(shop, path, sql, "reader", "11", None, (create,))
    assert told != [(answer,)] and "V009" in told


@pytest.mark.parametrize("create,call,answer", list(_OWN.values()), ids=list(_OWN))
@pytest.mark.parametrize(
    "sql", ["SELECT id FROM shop.item", "UPDATE shop.item SET note = 'x' RETURNING id"]
)
async def test_a_row_rule_calls_a_sources_own_macro(shop, tmp_path, sql, create, call, answer):
    path = str(tmp_path / "rows.duckdb")
    rule = f"id = 1 AND CAST({call} AS text) = '{answer}'"
    told, _ = await _outcome(shop, path, sql, "reader", "11", rule, (create,))
    assert told == [(1,)]
