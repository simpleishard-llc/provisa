# Copyright (c) 2026 Kenneth Stott
# Canary: 91e6d2b4-0c7a-4f35-8a1d-5b3f7c20e9d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: how each store an entity's links can live in replaces one entity's rows of a table in
one step (``EngineBackend.place_rows``): a transaction, one ``MERGE``, or ClickHouse's
``REPLACE PARTITION``; a step that fails leaves the rows before."""

# Requirements: REQ-2281, REQ-913

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
import sqlalchemy as sa
import sqlglot
from sqlglot import exp

from provisa.federation.clickhouse_quoting import ch_ident
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.engine import build_clickhouse_engine
from provisa.federation.placed_rows import PlacedRows, commit_in_store, rows_replaced_by
from provisa.federation.runtime import EngineRuntime
from provisa.transpiler.transpile import transpile
from tests.bound_statements import ch_authored

COLUMNS = (
    ("entity", "TEXT"),
    ("name", "TEXT"),
    ("score", "DOUBLE PRECISION"),
    ("seen_at", "TIMESTAMP"),
)
#: The table as it stands: two rows of the entity to replace, one of another.
OLD = [("party", "old"), ("party", "older"), ("site", "kept")]
NEW = [("party", "new"), ("site", "kept")]


def _placed(
    db: str | None, *, table: str = "links", stage: str = "stage", catalog: str | None = None
) -> PlacedRows:
    """The entity's rows of ``table`` replaced by those of ``stage``."""
    rows = exp.select(*(exp.column(n) for n, _ in COLUMNS)).from_(
        exp.table_(stage, db=db, catalog=catalog, quoted=True)
    )
    return PlacedRows(
        exp.table_(table, db=db, catalog=catalog, quoted=True), COLUMNS, "entity", "party", rows
    )


def _only_removed(placed: PlacedRows) -> PlacedRows:
    return PlacedRows(placed.table, placed.columns, placed.key, placed.value, None)


# -- one MERGE: Snowflake, BigQuery, Databricks -----------------------------------------------------


@pytest.fixture
def duck():
    con = duckdb.connect()
    for table in ("links", "stage"):
        con.execute(
            f"CREATE TABLE {table} (entity TEXT, name TEXT, score DOUBLE, seen_at TIMESTAMP)"
        )
    con.executemany("INSERT INTO links VALUES (?, ?, 1.0, NULL)", OLD)
    con.execute("INSERT INTO stage VALUES ('party', 'new', 0.5, TIMESTAMP '2026-12-23 10:00:00')")
    yield con
    con.close()


def _merged(con: Any, placed: PlacedRows) -> list[tuple]:
    con.execute(transpile(placed.merge(), "duckdb", generated=False))
    return con.execute("SELECT entity, name FROM links ORDER BY ALL").fetchall()


def test_one_merge_replaces_the_rows_of_one_key(duck):
    assert _merged(duck, _placed(None)) == NEW
    [(score, at)] = duck.execute("SELECT score, seen_at FROM links WHERE name = 'new'").fetchall()
    assert score == 0.5 and str(at) == "2026-12-23 10:00:00"


def test_a_merge_with_no_new_rows_removes_the_old(duck):
    duck.execute("DELETE FROM stage")
    assert _merged(duck, _placed(None)) == [("site", "kept")]


def test_a_merge_where_no_old_rows_stand_adds_the_new(duck):
    duck.execute("DELETE FROM links WHERE entity = 'party'")
    assert _merged(duck, _placed(None)) == NEW


def test_rows_only_removed_take_one_delete(duck):
    assert _merged(duck, _only_removed(_placed(None))) == [("site", "kept")]


@pytest.mark.parametrize("engine", ["snowflake", "bigquery", "databricks"])
def test_a_warehouse_whose_unit_is_the_statement_is_sent_one_merge_a_table(engine):
    from provisa.federation.bigquery_backend import BigQueryBackend
    from provisa.federation.databricks_backend import DatabricksBackend
    from provisa.federation.snowflake_backend import SnowflakeBackend

    backend = {
        "snowflake": SnowflakeBackend,
        "bigquery": BigQueryBackend,
        "databricks": DatabricksBackend,
    }[engine]
    sent: list[str] = []

    class Runtime:
        def engine_physical(self, tree: exp.Expr) -> exp.Expr:
            return tree

        def bound(self, physical: exp.Expr, values: Any) -> Any:
            from provisa.transpiler.bind_style import BoundStatement

            text = transpile(physical, engine, generated=False)
            return BoundStatement(text, tuple(values), None)

        async def execute_engine(self, statement: Any, *, authorization: Any) -> Any:
            sent.append(statement.text)

    placed = [_placed("s"), _placed("s", table="other")]
    asyncio.run(backend.place_rows(object.__new__(backend), None, Runtime(), placed, reason="t"))
    assert [s.split()[0] for s in sent] == ["MERGE", "MERGE"]
    for statement in sent:
        assert "WHEN MATCHED THEN DELETE" in statement
        assert "WHEN NOT MATCHED AND" in statement and "THEN INSERT (" in statement


# -- one transaction: a relational store ------------------------------------------------------------


@pytest.fixture
def relational(tmp_path):
    """A relational store holding two link tables and the rows to put in them."""
    dsn = f"sqlite:///{tmp_path / 'store.db'}"
    engine = sa.create_engine(dsn)
    with engine.begin() as conn:
        for table in ("links", "other", "stage"):
            conn.exec_driver_sql(
                f"CREATE TABLE {table} (entity TEXT, name TEXT NOT NULL, score REAL, seen_at TIMESTAMP)"
            )
        for table in ("links", "other"):
            for row in OLD:
                conn.exec_driver_sql(f"INSERT INTO {table} (entity, name) VALUES (?, ?)", row)
        conn.exec_driver_sql("INSERT INTO stage (entity, name) VALUES ('party', 'new')")
    yield SimpleNamespace(dsn=dsn, engine=engine)
    engine.dispose()


def _rows(engine: Any, table: str) -> list[tuple]:
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(f"SELECT entity, name FROM {table} ORDER BY entity, name")
        return [tuple(r) for r in rows]


def test_a_relational_store_replaces_every_tables_rows_in_one_transaction(relational):
    # The engine's catalog of the store is no name of the store's own.
    commit_in_store(
        relational.dsn,
        [_placed("main", catalog="mat_store"), _placed("main", table="other", catalog="mat_store")],
    )
    assert _rows(relational.engine, "links") == NEW
    assert _rows(relational.engine, "other") == NEW


def test_a_transaction_that_fails_leaves_every_tables_rows(relational):
    failing = _placed("main", table="other", stage="no_such_stage")
    with pytest.raises(sa.exc.OperationalError, match="no_such_stage"):
        commit_in_store(relational.dsn, [_placed("main"), failing])
    assert _rows(relational.engine, "links") == OLD
    assert _rows(relational.engine, "other") == OLD


def _trino_backend(dsn: str) -> Any:
    from provisa.federation.backend import TrinoBackend

    backend = object.__new__(TrinoBackend)
    backend.engine = SimpleNamespace(materialize_store=lambda: dsn)
    return backend


def test_trino_changes_its_stores_rows_in_the_stores_own_transaction(relational):
    """REQ-2281: Trino refuses an UPDATE or DELETE it would make a merge of on a table with no
    primary key, so none is sent to it (the runtime is None), and one that fails undoes those
    before it."""
    renamed = sqlglot.parse_one(
        "UPDATE provisa_admin.main.other SET name = (SELECT s.name FROM provisa_admin.main.stage s "
        "WHERE s.entity = provisa_admin.main.other.entity) WHERE entity IN (SELECT entity FROM provisa_admin.main.stage)",
        read="postgres",
    )
    written = renamed.sql("postgres")
    backend = _trino_backend(relational.dsn)
    failing = _placed("main", stage="no_such_stage")
    with pytest.raises(sa.exc.OperationalError, match="no_such_stage"):
        asyncio.run(backend.write_store(None, None, [renamed], [failing], reason="t"))
    assert _rows(relational.engine, "other") == OLD
    placed = [_placed("main", catalog="provisa_admin")]
    asyncio.run(backend.write_store(None, None, [renamed], placed, reason="t"))
    assert _rows(relational.engine, "links") == NEW
    assert {name for entity, name in _rows(relational.engine, "other") if entity == "party"} == {
        "new"
    }
    assert renamed.sql("postgres") == written


def test_trino_makes_a_table_before_the_transaction_that_fills_it(relational):
    """REQ-2281: entities of one domain are built side by side and share its tables. One made in a
    build's transaction is unseen by the other's, whose own then fails as it is committed."""
    sent: list[str] = []

    class Runtime:
        def engine_physical(self, tree: exp.Expr) -> exp.Expr:
            return tree

        def bound(self, physical: exp.Expr, values: Any) -> Any:
            from provisa.transpiler.bind_style import BoundStatement

            return BoundStatement(transpile(physical, "sqlite", generated=False), (), None)

        async def execute_engine(self, statement: Any, *, authorization: Any) -> Any:
            sent.append(statement.text)
            with relational.engine.begin() as conn:
                conn.exec_driver_sql(statement.text)

    statements = [
        sqlglot.parse_one(text, read="postgres")
        for text in (
            "DELETE FROM main.other WHERE entity = 'party'",
            "CREATE TABLE IF NOT EXISTS main.shared (entity TEXT, name TEXT)",
            "INSERT INTO main.shared SELECT entity, name FROM main.stage",
        )
    ]
    backend = _trino_backend(relational.dsn)
    asyncio.run(backend.write_store(None, Runtime(), statements, [], reason="t"))
    assert [s.split()[0] for s in sent] == ["CREATE"]
    assert _rows(relational.engine, "shared") == [("party", "new")]
    assert _rows(relational.engine, "other") == [("site", "kept")]


class _Written:
    """The runtime a store engine's statements are written by."""

    def engine_physical(self, tree: exp.Expr) -> exp.Expr:
        return tree

    def render(self, tree: exp.Expr) -> str:
        return transpile(tree, "sqlite", generated=False)


def _url_backend(engine: Any) -> Any:
    from provisa.federation.sqlalchemy_backend import SqlAlchemyBackend

    backend = object.__new__(SqlAlchemyBackend)
    backend._runtime_for = lambda state: SimpleNamespace(_sa=engine)
    return backend


def test_a_url_engine_replaces_rows_in_one_transaction_of_its_own(relational):
    backend = _url_backend(relational.engine)
    failing = _placed("main", table="other", stage="no_such_stage")
    with pytest.raises(sa.exc.OperationalError, match="no_such_stage"):
        asyncio.run(backend.place_rows(None, _Written(), [_placed("main"), failing], reason="t"))
    assert _rows(relational.engine, "links") == OLD
    asyncio.run(backend.place_rows(None, _Written(), [_placed("main")], reason="t"))
    assert _rows(relational.engine, "links") == NEW


def test_a_url_engine_with_no_transaction_is_refused_by_name():
    backend = _url_backend(SimpleNamespace(dialect=SimpleNamespace(name="hive")))
    with pytest.raises(NotImplementedError, match="'hive'.*in one step"):
        asyncio.run(backend.place_rows(None, _Written(), [_placed("s")], reason="t"))


def test_fabric_and_synapse_commit_the_rows_once_on_a_connection_of_their_own():
    from provisa.federation.mssql_warehouse_backend import FabricBackend

    did: list[str] = []

    class Connection:
        def __init__(self, fails: bool) -> None:
            self.fails = fails

        def cursor(self) -> Any:
            def execute(sql: str) -> None:
                if self.fails and sql.startswith("INSERT"):
                    raise RuntimeError("no space")
                did.append(sql.split()[0])

            return SimpleNamespace(execute=execute, close=lambda: None)

        def commit(self) -> None:
            did.append("commit")

        def close(self) -> None:
            did.append("close")

    def backend(*, fails: bool) -> Any:
        made = object.__new__(FabricBackend)
        made._runtime_for = lambda state: SimpleNamespace(_connect=lambda: Connection(fails))
        return made

    asyncio.run(backend(fails=False).place_rows(None, _Written(), [_placed("s")], reason="t"))
    assert did == ["DELETE", "INSERT", "commit", "close"]
    did.clear()
    with pytest.raises(RuntimeError, match="no space"):
        asyncio.run(backend(fails=True).place_rows(None, _Written(), [_placed("s")], reason="t"))
    assert did == ["DELETE", "close"]


# -- one partition replaced: ClickHouse -------------------------------------------------------------

DB = "placed_rows"


@pytest.fixture(scope="module")
def chdb():
    runtime = ClickHouseFederationRuntime.embedded()
    yield runtime
    runtime.close()


@pytest.fixture
def clickhouse(chdb, monkeypatch):
    """The ClickHouse engine on the embedded chdb, its database holding the links (created as an
    entity's link table is) and the rows to put in them."""
    monkeypatch.setattr("provisa.federation.engine.configured_engine_url", lambda: None)
    monkeypatch.setattr("provisa.federation.engine.configured_materialize_url", lambda: None)
    engine = build_clickhouse_engine()
    monkeypatch.setattr(engine.backend, "_runtime_for", lambda state: chdb)
    monkeypatch.setattr(engine.backend, "_store_runtime", lambda: chdb)
    state = SimpleNamespace(view_sql_map={}, active_org_id="acme", source_types={})
    runtime = EngineRuntime(engine, state)
    state.federation_engine = runtime
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)

    def run(sql: str) -> list[tuple]:
        return [tuple(r) for r in chdb._backend.query(sql)[0]]

    chdb.run_sync(ch_authored(f"DROP DATABASE IF EXISTS {ch_ident(DB)}"))
    chdb.run_sync(ch_authored(f"CREATE DATABASE {ch_ident(DB)}"))
    for table in ("links", "stage"):
        create = _create(table)
        asyncio.run(_send(runtime, rows_replaced_by(create, "entity")))
    for entity, name in OLD:
        chdb._backend.command(
            f"INSERT INTO {DB}.links (entity, name) VALUES ('{entity}', '{name}')"
        )
    chdb._backend.command(f"INSERT INTO {DB}.stage (entity, name) VALUES ('party', 'new')")
    yield SimpleNamespace(runtime=runtime, run=run, chdb=chdb)
    chdb.run_sync(ch_authored(f"DROP DATABASE IF EXISTS {ch_ident(DB)}"))


def _create(table: str) -> exp.Create:
    from provisa.entities.sql_tree import create_table

    return create_table(exp.table_(table, db=DB, quoted=True), COLUMNS)


async def _send(runtime: EngineRuntime, tree: exp.Expr) -> None:
    from provisa.federation.execution_auth import run_as_system

    await run_as_system(runtime, runtime.engine_physical(tree), "test")


def _links(clickhouse: Any) -> list[tuple]:
    return clickhouse.run(f"SELECT entity, name FROM {DB}.links ORDER BY entity, name")


def _place(clickhouse: Any, *placed: PlacedRows) -> None:
    asyncio.run(clickhouse.runtime.place_rows(list(placed), reason="test"))


def test_clickhouse_replaces_the_partition_of_one_key(clickhouse):
    assert _links(clickhouse) == OLD
    _place(clickhouse, _placed(DB))
    assert _links(clickhouse) == NEW
    assert clickhouse.run(f"SELECT name FROM system.tables WHERE database = '{DB}' ORDER BY 1") == [
        ("links",),
        ("stage",),
    ]


def test_clickhouse_removes_the_partition_of_a_key_with_no_new_rows(clickhouse):
    _place(clickhouse, _only_removed(_placed(DB)))
    assert _links(clickhouse) == [("site", "kept")]


def test_clickhouse_removes_the_partition_of_a_key_whose_new_rows_are_none(clickhouse):
    placed = _placed(DB)
    assert placed.rows is not None
    none = placed.rows.copy().where(exp.false())  # type: ignore[attr-defined]
    _place(clickhouse, PlacedRows(placed.table, placed.columns, placed.key, placed.value, none))
    assert _links(clickhouse) == [("site", "kept")]


def test_a_clickhouse_step_that_fails_leaves_the_rows_and_the_next_one_runs(clickhouse):
    with pytest.raises(Exception, match="no_such_stage"):
        _place(clickhouse, _placed(DB, stage="no_such_stage"))
    assert _links(clickhouse) == OLD
    _place(clickhouse, _placed(DB))
    assert _links(clickhouse) == NEW


def test_a_clickhouse_table_of_another_layout_is_told_from_one_laid_out_by_key(clickhouse):
    asyncio.run(_send(clickhouse.runtime, _create("plain")))

    def laid_out(table: str) -> bool:
        return asyncio.run(clickhouse.runtime.lays_out_placed_rows(schema=DB, table=table))

    assert laid_out("links") is True
    assert laid_out("plain") is False


def test_no_other_store_partitions_a_link_table():
    from provisa.entities.build import create_links

    written = transpile(create_links(exp.table_("links", db="s")), "postgres", generated=False)
    assert "PARTITION" not in written


# -- the mark naming a table's key column (REQ-039) ------------------------------------------------


@pytest.fixture
def clickhouse_text(monkeypatch):
    """A statement as one ClickHouse engine runtime, shared by every caller, writes it."""
    monkeypatch.setattr("provisa.federation.engine.configured_engine_url", lambda: None)
    monkeypatch.setattr("provisa.federation.engine.configured_materialize_url", lambda: None)
    state = SimpleNamespace(view_sql_map={}, replica_routes=None, schema_build_cache={"tables": []})
    runtime = EngineRuntime(build_clickhouse_engine(), state)
    return lambda tree: runtime.render(runtime.engine_physical(tree))


def test_a_create_table_carrying_the_plain_mark_is_laid_out_as_one_carrying_none(clickhouse_text):
    marked = _create("links")
    marked.meta["rows_replaced_by"] = "name"
    assert clickhouse_text(marked) == clickhouse_text(_create("links"))


def test_a_statements_key_column_is_its_own_and_no_later_statements(clickhouse_text):
    """The runtime keeps nothing of the mark: the same statement sent marked by one column, by
    another and not at all is laid out as each says, whoever sent the one before."""

    def layout(tree: exp.Create) -> str:
        return clickhouse_text(tree).partition("PARTITION BY ")[2]

    by_entity = layout(rows_replaced_by(_create("links"), "entity"))
    by_name = layout(rows_replaced_by(_create("links"), "name"))
    assert "entity" in by_entity and "name" not in by_entity
    assert "name" in by_name and "entity" not in by_name
    assert layout(_create("links")) == ""
    assert layout(rows_replaced_by(_create("links"), "entity").copy()) == by_entity


def test_a_read_carries_no_key_column(clickhouse_text):
    """Only a CREATE TABLE is laid out by the mark, so no kept read is written by it."""
    read = exp.select("name").from_(exp.table_("links", db=DB, quoted=True))
    plain = clickhouse_text(read.copy())
    created = rows_replaced_by(_create("links"), "entity")
    read.meta.update(created.meta)
    assert clickhouse_text(read) == plain
