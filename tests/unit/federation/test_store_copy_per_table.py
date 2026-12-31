# Copyright (c) 2026 Kenneth Stott
# Canary: a41a73e4-700c-49ba-aabe-56c0065cf5d9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An engine's copy of a store table is kept until that table is written (REQ-1901): not a write to
another table, a read of the store, or a statement that changes nothing."""

# Requirements: REQ-1901, REQ-1865

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import datetime

import pyarrow as pa
import pytest
import sqlglot.expressions as exp

from provisa.executor.session import StoreBrokerSession, write_table
from provisa.federation import store_changes
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime, _local_store_name
from provisa.federation.materialize_broker import get_broker
from provisa.federation.store_changes import StoreChanges, Written, written_by
from tests.bound_statements import duck

COLUMNS = [("id", "INTEGER"), ("amount", "INTEGER")]


@pytest.fixture(params=["file", "memory"])
def store(request, tmp_path, monkeypatch):
    """A runtime over a store of two tables, the broker of that store, and the tables fetched."""
    from provisa.federation import materialize_broker

    monkeypatch.setattr(materialize_broker, "_memory_store", None)
    path = str(tmp_path / "mat.duckdb") if request.param == "file" else ":memory:"
    runtime = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{path}")
    runtime.ensure_materialize_attached()
    broker = runtime._store_broker
    for n, table in enumerate(("a", "b")):
        broker.persist("s", table, COLUMNS, [{"id": n, "amount": 10}], "replace", None)
    fetched: list[str] = []
    real = broker.fetch_arrow

    def _spy(schema, table):
        fetched.append(table)
        return real(schema, table)

    monkeypatch.setattr(broker, "fetch_arrow", _spy)
    return runtime, broker, fetched


def _amounts(runtime, table="a"):
    return runtime.run_sync(duck(f"SELECT amount FROM mat_store.s.{table} ORDER BY id")).rows


def _by_session(sql):
    return lambda broker: StoreBrokerSession(broker).execute(sql)


def _writing(table, sql, params=None):
    return lambda broker: write_table(StoreBrokerSession(broker), "s", table, sql, params)


def _node(table):
    return exp.table_(table, db="s", catalog="mat_store")


def _by_tree(*statements):
    return lambda broker: broker.execute_all(
        [s.sql(dialect="duckdb") for s in statements], written=written_by(*statements)
    )


ROW = exp.select("9", "99")


LEAVES_A = {
    "a write to another table": lambda b: b.persist(
        "s", "b", COLUMNS, [{"id": 1, "amount": 2}], "replace", None
    ),
    "a build swapped into another table": lambda b: (
        b.replica_begin("s", "b", "b_build", COLUMNS),
        b.replica_swap("s", "b", "b_build"),
    ),
    "another table's insert": _writing(
        "b", 'INSERT INTO "mat_store"."s"."b" VALUES (?, ?)', [5, 5]
    ),
    "another table dropped": _writing("b", "DROP TABLE IF EXISTS mat_store.s.b"),
    "trees that write another table": _by_tree(
        exp.delete(_node("b")),
        exp.insert(ROW, _node("b"), columns=["id", "amount"]),
        exp.Drop(tables=[_node("b")], kind="TABLE"),
        exp.Create(this=_node("b"), kind="TABLE", expression=ROW),
    ),
    "the tables listed": lambda b: b.tables("s"),
    "the rows counted": lambda b: b.row_counts("s"),
    "the columns read": lambda b: b.table_columns("s", "a"),
    "the table read as Arrow": lambda b: b.read_arrow("SELECT * FROM mat_store.s.a"),
    "a query": _by_session("SELECT count(*) FROM mat_store.s.a"),
    "a query with a WITH": _by_session("WITH x AS (SELECT * FROM mat_store.s.a) SELECT * FROM x"),
    "its statistics gathered": _by_session("ANALYZE mat_store.s.a"),
    "a reconcile that keeps it": lambda b: b.reconcile("s", "a", COLUMNS),
    "a row cache already there": lambda b: b.ensure_row_cache_table("s", "a", COLUMNS),
}


@pytest.mark.parametrize("what", LEAVES_A)
def test_the_copy_is_kept_through(store, what):
    runtime, broker, fetched = store
    assert _amounts(runtime) == [(10,)]
    LEAVES_A[what](broker)
    assert _amounts(runtime) == [(10,)]
    assert fetched == ["a"]


CHANGES_A = {
    "an insert": _writing("a", "INSERT INTO mat_store.s.a VALUES (9, 99)"),
    "an insert under the name in other letters": lambda b: write_table(
        StoreBrokerSession(b), "S", "A", "INSERT INTO mat_store.s.a VALUES (9, 99)"
    ),
    "a write that does not say its table": _by_session("INSERT INTO mat_store.s.a VALUES (9, 99)"),
    "a tree that writes it": _by_tree(exp.insert(ROW, _node("a"))),
    "one of several trees": _by_tree(exp.delete(_node("b")), exp.insert(ROW, _node("a"))),
}


@pytest.mark.parametrize("what", CHANGES_A)
def test_the_copy_is_made_again_after(store, what):
    runtime, broker, fetched = store
    assert _amounts(runtime) == [(10,)]
    CHANGES_A[what](broker)
    assert _amounts(runtime) == [(10,), (99,)]
    assert fetched == ["a", "a"]


def test_the_copy_is_made_again_after_rows_landed_by_a_join(store):
    """The row-level replica such rows land in keeps when each was fetched (REQ-1865)."""
    runtime, broker, fetched = store
    columns = [*COLUMNS, ("_row_cached_at", "TIMESTAMP"), ("_row_expires_at", "TIMESTAMP")]
    at = datetime(2026, 1, 1)
    stamp = {"_row_cached_at": at, "_row_expires_at": at}
    broker.ensure_row_cache_table("s", "a", columns)
    broker.persist("s", "a", columns, [{"id": 1, "amount": 10, **stamp}], "replace", None)
    assert _amounts(runtime) == [(10,)]
    left = broker.replace_joined_rows(
        "s",
        "a",
        columns,
        ["id"],
        by="id",
        values=[9],
        parts=[pa.table({"id": [9], "amount": [99]} | {name: [at] for name in stamp})],
        asked=[],
        recorded=[],
        fetched_at=at,
    )
    assert left == []
    assert _amounts(runtime) == [(10,), (99,)]
    assert fetched == ["a", "a"]


def test_a_table_renamed_into_place_is_read_as_the_new_one(store):
    runtime, broker, _fetched = store
    assert _amounts(runtime) == [(10,)]
    broker.execute("INSERT INTO mat_store.s.b VALUES (7, 7)")
    broker.execute("DROP TABLE mat_store.s.a")
    broker.execute("ALTER TABLE mat_store.s.b RENAME TO a")
    assert _amounts(runtime) == [(10,), (7,)]


def test_another_processs_write_makes_only_its_table_stale(tmp_path):
    path = str(tmp_path / "mat.duckdb")
    runtime = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{path}")
    runtime.ensure_materialize_attached()
    broker = runtime._store_broker
    for table in ("a", "b"):
        broker.persist("s", table, COLUMNS, [{"id": 1, "amount": 10}], "replace", None)
    assert _amounts(runtime) == _amounts(runtime, "b") == [(10,)]
    held = dict(runtime._store_copy_canary)
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from provisa.federation.materialize_broker import get_broker; "
            "from provisa.federation.store_changes import Written; "
            "get_broker(sys.argv[1]).execute('INSERT INTO mat_store.s.a VALUES (9, 99)', "
            "written=Written(('s', 'a')))",
            path,
        ],
        check=True,
    )
    assert _amounts(runtime) == [(10,), (99,)]
    assert _amounts(runtime, "b") == [(10,)]
    moved = {k for k, canary in runtime._store_copy_canary.items() if canary != held[k]}
    assert moved == {_local_store_name("s", "a")}


def test_a_sessions_rows_written_in_place_make_only_their_table_stale(store):
    from provisa.federation.session_rows import DuckDBSessionRows

    runtime, broker, fetched = store
    assert _amounts(runtime) == _amounts(runtime, "b") == [(10,)]
    rows = DuckDBSessionRows(broker)
    batch = pa.record_batch({"id": pa.array([9]), "amount": pa.array([99])})
    asyncio.run(rows.insert("s", "a", COLUMNS, batch))
    assert _amounts(runtime) == [(10,), (99,)]
    asyncio.run(rows.index("s", "a", ("id",)))  # an index changes no row
    assert _amounts(runtime) == [(10,), (99,)]
    asyncio.run(rows.delete("s", "a", ("id",), [(9,)]))
    assert _amounts(runtime) == [(10,)]
    assert _amounts(runtime, "b") == [(10,)]
    assert fetched == ["a", "b", "a", "a"]


def test_a_store_not_written_yet_is_read_empty(tmp_path):
    broker = get_broker(str(tmp_path / "none.duckdb"))
    assert broker.tables("s") == [] and broker.row_counts("s") == {}
    assert broker.table_columns("s", "a") is None


def test_a_failed_write_makes_its_table_stale(store):
    runtime, broker, fetched = store
    _amounts(runtime)
    with pytest.raises(Exception, match="nope"):
        _writing("a", "INSERT INTO mat_store.s.a SELECT nope FROM mat_store.s.b")(broker)
    _amounts(runtime)
    assert fetched == ["a", "a"]


@pytest.mark.parametrize("leaves_record", [True, False])
def test_a_store_made_anew_at_the_path_is_not_taken_for_the_old_one(tmp_path, leaves_record):
    """However many writes the new store has had, and whether or not the old one's record went
    with its file."""
    path = str(tmp_path / "mat.duckdb")
    runtime = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{path}")
    runtime.ensure_materialize_attached()
    broker = runtime._store_broker
    broker.persist("s", "a", COLUMNS, [{"id": 1, "amount": 10}], "replace", None)
    assert _amounts(runtime) == [(10,)]
    canary = broker.canary()
    os.remove(path)
    if not leaves_record:
        os.remove(path + ".changes")
    broker.persist("s", "b", COLUMNS, [{"id": 1, "amount": 1}], "replace", None)
    assert not broker.holds("s", "a", canary)
    broker.persist("s", "a", COLUMNS, [{"id": 1, "amount": 20}], "replace", None)
    for _ in range(5):
        broker.persist("s", "b", COLUMNS, [{"id": 1, "amount": 1}], "replace", None)
    assert not broker.holds("s", "a", canary)
    assert _amounts(runtime) == [(20,)]


def test_a_rename_may_have_changed_any_table():
    renamed = exp.Alter(this=_node("b"), kind="TABLE", actions=[exp.AlterRename(this=_node("a"))])
    assert written_by(exp.delete(_node("b"))).tables == {("s", "b")}
    both = exp.Drop(tables=[_node("a"), _node("b")], kind="TABLE")
    assert written_by(both).tables == {("s", "a"), ("s", "b")}
    assert written_by(exp.delete(_node("b")), renamed).every


def test_the_record_is_parsed_again_only_once_it_moved(tmp_path, monkeypatch):
    from provisa.federation import materialize_broker

    broker = get_broker(str(tmp_path / "mat.duckdb"))
    broker.persist("s", "a", COLUMNS, [], "replace", None)
    canary = broker.canary()
    parsed = []
    real = materialize_broker.json.load
    monkeypatch.setattr(materialize_broker.json, "load", lambda f: (parsed.append(1), real(f))[1])
    assert broker.holds("s", "a", canary) and broker.holds("s", "a", canary)
    assert parsed == []
    broker.persist("s", "b", COLUMNS, [], "replace", None)
    assert broker.holds("s", "a", canary) and not broker.holds("s", "b", canary)
    assert len(parsed) <= 1


def test_the_record_of_changes_stays_small(monkeypatch):
    monkeypatch.setattr(store_changes, "_MAX_TABLES_TOLD", 3)
    changes = StoreChanges(1, 1)
    for n in range(4):
        changes = changes.after(Written(("s", f"t{n}")))
    assert changes.tables == {}
    assert not changes.holds("s", "t0", 2)  # told apart no more: made again once
    assert changes.holds("s", "t0", changes.generation)
