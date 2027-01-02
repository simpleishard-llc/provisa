# Copyright (c) 2026 Kenneth Stott
# Canary: a4ffed27-6cfd-467e-9da2-3879df972188
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Reversible environment's kept mutations (REQ-1942): what a mutation is kept as, and a table
read with its change log applied -- the latest version of each key, a deleted key left out."""

# Requirements: REQ-1942

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.core.env_changes import LOG_ROW, overlay
from provisa.pgwire.kept_mutations import _reads
from tests.helpers import stand_in_plan
from tests.bound_statements import handed


def overlay_sql(
    base: str, log: str, key: list[str], columns: list[str], log_filter: str | None = None
) -> str:
    """The overlay (an AST) of ``base`` with the change log ``log``, as the text DuckDB runs."""
    applied = overlay(
        sqlglot.parse_one(base, read="postgres"),
        (log,),
        key,
        [(c, c) for c in columns],
        None if log_filter is None else sqlglot.parse_one(log_filter, read="postgres"),
    )
    return applied.sql(dialect="postgres")


def _log(con: duckdb.DuckDBPyConnection, versions: list[tuple]) -> None:
    con.execute('CREATE TABLE log ("__seq" BIGINT, "__op" VARCHAR, id INTEGER, region VARCHAR)')
    con.executemany("INSERT INTO log VALUES (?, ?, ?, ?)", versions)


def test_a_read_shows_the_latest_version_of_each_key_and_drops_deleted_keys():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE orders AS SELECT * FROM (VALUES (1, 'east'), (2, 'west'), (3, 'north')) t(id, region)"
    )
    _log(
        con,
        [
            (1, "upsert", 1, "south"),
            (2, "upsert", 1, "centre"),  # the later version wins
            (3, "delete", 2, None),
            (4, "upsert", 9, "north"),
            (5, "upsert", 3, "x"),
            (6, "delete", 3, None),  # deleted after being changed
        ],
    )
    sql = overlay_sql("SELECT * FROM orders", "log", ["id"], ["id", "region"])
    rows = con.execute(f"SELECT * FROM ({sql}) s ORDER BY id").fetchall()
    assert rows == [(1, "centre"), (9, "north")]


def test_the_row_filter_reaches_the_kept_versions_too():
    con = duckdb.connect()
    con.execute("CREATE TABLE orders AS SELECT * FROM (VALUES (1, 'east')) t(id, region)")
    _log(con, [(1, "upsert", 9, "west"), (2, "upsert", 8, "east")])
    sql = overlay_sql(
        "SELECT * FROM orders WHERE region = 'east'",
        "log",
        ["id"],
        ["id", "region"],
        f"{LOG_ROW}.region = 'east'",
    )
    assert con.execute(f"SELECT id FROM ({sql}) s ORDER BY id").fetchall() == [(1,), (8,)]


def _parsed(sql: str):
    return sqlglot.parse_one(sql, read="postgres")


def _text(read) -> str:
    return read.sql(dialect="postgres")


def test_an_insert_is_kept_as_the_rows_it_supplies():
    read, op, given = _reads(
        _parsed("INSERT INTO sales.orders (id, region) VALUES (9, 'north')"),
        ["id", "region"],
        ["id"],
    )
    assert op == "upsert" and given == ["id", "region"]
    assert duckdb.connect().execute(_text(read)).fetchall() == [(9, "north")]


def test_an_insert_naming_no_key_is_refused():
    with pytest.raises(PermissionError, match="every key column"):
        _reads(_parsed("INSERT INTO sales.orders (region) VALUES ('x')"), ["id", "region"], ["id"])


def test_an_update_is_kept_as_every_row_it_reaches_with_its_values_set():
    read, op, given = _reads(
        _parsed("UPDATE sales.orders SET region = upper(region) WHERE id = 1"),
        ["id", "region"],
        ["id"],
    )
    assert op == "upsert" and given == ["id", "region"]
    assert _text(read) == 'SELECT "id", UPPER(region) AS "region" FROM sales.orders WHERE id = 1'


def test_a_delete_is_kept_as_the_keys_it_reaches():
    read, op, given = _reads(
        _parsed("DELETE FROM sales.orders WHERE region = 'west'"), ["id", "region"], ["id"]
    )
    assert (op, given) == ("delete", ["id"])
    assert _text(read) == "SELECT \"id\" FROM sales.orders WHERE region = 'west'"


def test_a_merge_is_kept_as_what_each_of_its_clauses_writes():
    """A matched row takes the first matched clause whose condition holds; an unmatched source
    row the first unmatched clause."""
    from provisa.pgwire.kept_mutations import _merge_steps

    con = duckdb.connect()
    con.execute(
        "CREATE TABLE orders AS SELECT * FROM (VALUES (1, 'east'), (2, 'west'), (3, 'north')) "
        "t(id, region)"
    )
    con.execute(
        "CREATE TABLE incoming AS SELECT * FROM (VALUES (1, NULL), (2, 'south'), (7, 'new')) "
        "t(id, region)"
    )
    steps = _merge_steps(
        _parsed(
            "MERGE INTO orders AS t USING incoming AS s ON t.id = s.id "
            "WHEN MATCHED AND s.region IS NULL THEN DELETE "
            "WHEN MATCHED THEN UPDATE SET region = s.region "
            "WHEN NOT MATCHED THEN INSERT (id, region) VALUES (s.id, s.region)"
        ),
        ["id", "region"],
        ["id"],
    )
    got = [(op, sorted(con.execute(_text(read)).fetchall())) for read, op, _given in steps]
    assert got == [
        ("delete", [(1, 1)]),  # a matched row's key as it stood is read after what is kept
        ("upsert", [(2, "south", 2)]),  # 1 took the earlier clause
        ("upsert", [(7, "new")]),
    ]


def test_a_kept_merge_takes_out_of_a_row_only_the_key_it_read():
    """A source column may be registered, under an alias, by a name that begins as the key's does."""
    from provisa.pgwire.kept_mutations import _matched_keys, _refuse_a_row_twice

    stood = _matched_keys(["id"])
    rows = [{"id": 1, "_provisa_merge_keyed": "a", stood[0]: 1}]
    _refuse_a_row_twice([("upsert", rows)], stood)
    assert rows == [{"id": 1, "_provisa_merge_keyed": "a"}]


def test_a_merge_inserting_no_key_is_refused():
    from provisa.pgwire.kept_mutations import _merge_steps

    with pytest.raises(PermissionError, match="every key column"):
        _merge_steps(
            _parsed(
                "MERGE INTO orders AS t USING incoming AS s ON t.id = s.id "
                "WHEN NOT MATCHED THEN INSERT (region) VALUES (s.region)"
            ),
            ["id", "region"],
            ["id"],
        )


def test_a_kept_truncate_deletes_the_base_and_every_earlier_version():
    """TRUNCATE then INSERT reads as just the inserts; a version kept before the marker is gone."""
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE orders AS SELECT * FROM (VALUES (1, 'east'), (2, 'west')) t(id, region)"
    )
    _log(
        con,
        [
            (1, "upsert", 5, "early"),  # before the marker: gone with the base
            (2, "truncate", None, None),
            (3, "upsert", 9, "north"),
            (4, "upsert", 1, "after"),
        ],
    )
    sql = overlay_sql("SELECT * FROM orders", "log", ["id"], ["id", "region"])
    rows = con.execute(f"SELECT * FROM ({sql}) s ORDER BY id").fetchall()
    assert rows == [(1, "after"), (9, "north")]


def test_a_truncate_alone_leaves_nothing():
    con = duckdb.connect()
    con.execute("CREATE TABLE orders AS SELECT * FROM (VALUES (1, 'east')) t(id, region)")
    _log(con, [(1, "truncate", None, None)])
    sql = overlay_sql("SELECT * FROM orders", "log", ["id"], ["id", "region"])
    assert con.execute(f"SELECT * FROM ({sql}) s").fetchall() == []


def test_a_truncate_is_kept_as_one_marker_with_nothing_to_read():
    assert _reads(_parsed("TRUNCATE TABLE sales.orders"), ["id", "region"], ["id"]) == (
        None,
        "truncate",
        [],
    )


@pytest.mark.asyncio
async def test_a_kept_mutation_is_read_on_its_governed_tree(monkeypatch):
    """REQ-913: the kept write is the governed statement's tree, handed on as it is: what it would
    write is read from that tree, never from its text parsed again, and the tree is left as it
    was (a governed statement kept for its repeats serves many)."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import provisa.api.app as app
    from provisa.core import env_changes, environments, request_context
    from provisa.executor.result import QueryResult
    from provisa.pgwire import _pipeline
    from provisa.pgwire.kept_mutations import KeptMutation, keep

    read: list[str] = []
    kept: list[tuple[str, list]] = []

    async def _govern(sql, role_id, *, params=None, parsed, approved=False):
        assert approved, "the kept mutation's read is asked for a second time"
        read.append(sql)
        return stand_in_plan()

    async def _execute(plan, state):
        return QueryResult(rows=[(1, "x")], column_names=["id", "region"])

    async def _keep(conn, schema, table_id, types, op, rows, *, by):
        kept.append((op, rows))
        return len(rows)

    async def _rebuild():
        return None

    @asynccontextmanager
    async def _acquire():
        yield object()

    monkeypatch.setattr(_pipeline, "_govern_and_route", _govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", _execute)
    monkeypatch.setattr(env_changes, "keep", _keep)
    monkeypatch.setattr(app, "_rebuild_schemas", _rebuild)
    monkeypatch.setattr(environments, "org_schema", lambda org, env: "org_env")
    monkeypatch.setattr(request_context, "require_current_org", lambda: "org")
    monkeypatch.setattr(request_context, "active_env", lambda: "dev")
    columns = [
        {
            "column_name": "id",
            "data_type": "integer",
            "native_type": None,
            "is_primary_key": True,
            "embedding": False,
        },
        {"column_name": "region", "data_type": "varchar", "native_type": None, "embedding": False},
    ]
    state = SimpleNamespace(
        tables=[{"id": 7, "table_name": "orders", "columns": columns}],
        tenant_db=SimpleNamespace(
            acquire=_acquire, capabilities=SimpleNamespace(dialect="postgresql")
        ),
        _active_runtime=lambda: SimpleNamespace(kept={7}),
    )
    tree = _parsed("UPDATE sales.orders SET region = 'x' WHERE id = 1")
    result = await keep(KeptMutation(tree, 7, "writer", None), state)
    assert read == ['SELECT "id", \'x\' AS "region" FROM sales.orders WHERE id = 1']
    assert kept == [("upsert", [{"id": 1, "region": "x"}])]
    assert result.rowcount == 1
    assert tree.sql(dialect="postgres") == "UPDATE sales.orders SET region = 'x' WHERE id = 1"


def test_the_kept_write_is_the_admitted_tree_else_the_governed_one():
    """REQ-913: the write a Reversible environment keeps is handed on as a tree: the write as
    admitted apart where governance admitted one, else the governed statement itself."""
    from types import SimpleNamespace

    from provisa.pgwire._pipeline import _kept_write

    governed_tree = _parsed("DELETE FROM sales.orders WHERE id = 1")
    admitted = _parsed("DELETE FROM sales.orders WHERE id = 1 AND region = 'east'")
    assert _kept_write(SimpleNamespace(memo={}, tree=governed_tree)) is governed_tree
    assert (
        _kept_write(SimpleNamespace(memo={"admitted_write": admitted}, tree=governed_tree))
        is admitted
    )


def test_a_read_of_a_table_with_kept_mutations_is_the_engines():
    """REQ-1942, REQ-2387: the change log is on the control plane, read by the engine as its
    provisa_admin catalog; a source's own login never reads it, so no such read goes direct."""
    from types import SimpleNamespace

    from provisa.compiler.sql_types import CompilationContext
    from provisa.pgwire._pipeline import _forced_engine

    ctx = CompilationContext()
    ctx.kept = {7: (("provisa_admin", "org_env_kept", "__changes__7"), ["id"])}
    state = SimpleNamespace(
        source_types={"sales-pg": "postgresql"},
        source_pools=handed(SimpleNamespace(has=lambda sid: True)),
    )
    forced = _forced_engine({"sales-pg"}, None, {}, ctx, state, (7,))
    assert forced == ("reads kept mutations (the environment's change log)",)
    assert _forced_engine({"sales-pg"}, None, {}, ctx, state, (8,)) == ()
