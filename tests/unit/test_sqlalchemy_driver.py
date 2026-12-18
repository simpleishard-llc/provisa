# Copyright (c) 2026 Kenneth Stott
# Canary: 4a9c2e73-6b58-4d75-9e12-3c7a0d4f9e44
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""JDBCAlchemy fallback direct driver — write path breadth (REQ-229, REQ-550).

Exercised end-to-end against SQLite (a real engine, no extra dependency, and a source type with
no native async driver today) to prove the fallback does genuine writes and reads through the
same DirectDriver contract the native drivers implement.
"""

from __future__ import annotations

import pytest

from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver, _executable
from provisa.transpiler.bind_style import NAMED
from tests.bound_statements import authored, bound

# ---- what a statement is run as (REQ-913) -----------------------------------


def _sqlite(sql: str, values: list):
    """``sql`` written for the SQLAlchemy driver's ``:pN`` binding, as the DIRECT terminal
    writes it for a SQLite source."""
    return bound(sql, values, style=NAMED, dialect="sqlite")


def test_each_parameter_binds_by_its_own_number():
    # $10 is written :p10, never :p1 followed by a 0.
    statement = _sqlite("INSERT INTO t VALUES ($1, $2, $10)", [f"v{i}" for i in range(1, 11)])
    executable, bind = _executable(statement, NAMED)
    assert str(executable) == "INSERT INTO t VALUES (:p1, :p2, :p10)"
    assert bind["p1"] == "v1" and bind["p10"] == "v10"


def test_a_statement_with_no_values_is_run_as_its_text():
    executable, bind = _executable(authored("SELECT 1"), NAMED)
    assert str(executable) == "SELECT 1"
    assert bind == {}


# ---- lifecycle --------------------------------------------------------------


@pytest.mark.asyncio
async def test_is_connected_lifecycle(tmp_path):
    drv = SQLAlchemyDriver("sqlite")
    assert drv.is_connected is False
    await drv.connect("", 0, str(tmp_path / "db.sqlite"), "", "")
    assert drv.is_connected is True
    await drv.close()
    assert drv.is_connected is False


# ---- real write + read roundtrip -------------------------------------------


@pytest.mark.asyncio
async def test_write_then_read_roundtrip(tmp_path):
    drv = SQLAlchemyDriver("sqlite")
    await drv.connect("", 0, str(tmp_path / "db.sqlite"), "", "")
    try:
        await drv.execute_ddl(authored("CREATE TABLE person (id INTEGER, name TEXT)"))
        # WRITE — the whole point: a mutation reaches the store and commits.
        await drv.execute(_sqlite("INSERT INTO person (id, name) VALUES ($1, $2)", [1, "ada"]))
        await drv.execute(_sqlite("INSERT INTO person (id, name) VALUES ($1, $2)", [2, "grace"]))
        # READ — returns QueryResult(rows as tuples, column_names) like the native drivers.
        result = await drv.execute(authored("SELECT id, name FROM person ORDER BY id"))
        assert result.column_names == ["id", "name"]
        assert result.rows == [(1, "ada"), (2, "grace")]
    finally:
        await drv.close()


@pytest.mark.asyncio
async def test_write_commits_across_connections(tmp_path):
    # A write must be durable (committed), not rolled back when the connection returns to the pool.
    db = str(tmp_path / "db.sqlite")
    w = SQLAlchemyDriver("sqlite")
    await w.connect("", 0, db, "", "")
    await w.execute_ddl(authored("CREATE TABLE t (n INTEGER)"))
    await w.execute(_sqlite("INSERT INTO t (n) VALUES ($1)", [42]))
    await w.close()

    r = SQLAlchemyDriver("sqlite")
    await r.connect("", 0, db, "", "")
    try:
        result = await r.execute(authored("SELECT n FROM t"))
        assert result.rows == [(42,)]
    finally:
        await r.close()


# ---- REQ-913: a SQLite write is known from the statement's tree ------------


def _text_of(statement, other):
    """``statement`` with the text of ``other``: its tree alone left to say what it does."""
    import dataclasses

    return dataclasses.replace(statement, text=other.text)


@pytest.mark.asyncio
async def test_a_sqlite_write_is_decided_from_the_tree_not_the_text(tmp_path, monkeypatch):
    drv = SQLAlchemyDriver("sqlite")
    await drv.connect("", 0, str(tmp_path / "db.sqlite"), "", "")
    await drv.execute_ddl(authored("CREATE TABLE t (a INTEGER)"))
    taken: list[str] = []
    locked = drv._sqlite_write

    def _recorded(engine):
        taken.append("write")
        return locked(engine)

    monkeypatch.setattr(drv, "_sqlite_write", _recorded)
    try:
        select = authored("SELECT 1", "sqlite", NAMED)
        # A tree that inserts, whatever its text says, takes the write path ...
        insert = _text_of(authored("INSERT INTO t VALUES (1)", "sqlite", NAMED), select)
        await drv.execute(insert)
        assert taken == ["write"]
        # ... and a tree that reads does not, whatever its text says.
        await drv.execute(_text_of(select, authored("DELETE FROM t", "sqlite", NAMED)))
        assert taken == ["write"]
    finally:
        await drv.close()


@pytest.mark.parametrize(
    ("sql", "writes"),
    [
        ("SELECT 1", False),
        ("SELECT 1 UNION ALL SELECT 2", False),
        ("PRAGMA table_info(t)", False),
        ("EXPLAIN SELECT 1", False),
        ("ANALYZE t", False),
        ("INSERT INTO t VALUES (1)", True),
        ("UPDATE t SET a = 1", True),
        ("DELETE FROM t", True),
        ("CREATE TABLE t (a INTEGER)", True),
        ("DROP TABLE t", True),
    ],
)
def test_what_a_statement_writes_is_read_from_its_tree(sql, writes):
    assert authored(sql, "sqlite", NAMED).writes is writes


def test_a_statement_with_no_tree_is_refused_a_write_decision():
    from provisa.transpiler.bind_style import BoundStatement

    with pytest.raises(TypeError, match="no tree"):
        BoundStatement("INSERT INTO t VALUES (1)", (), None).writes
