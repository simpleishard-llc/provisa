# Copyright (c) 2026 Kenneth Stott
# Canary: 6b144bc9-bbe6-4f6e-ad1e-dc4c24a69703
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: a GRAPH_TABLE answers the rows of the joins written by hand whichever engine runs them.
Each statement is written out and written for the engine as the pipeline does; that a role's rights
are the same through either spelling is tests/unit/test_graph_table_rows.py's."""

# Requirements: REQ-2515

from __future__ import annotations

import os
import uuid
from typing import Any

import duckdb
import pytest
import sqlglot.expressions as exp

from provisa.gql.label_map import CypherLabelMap
from provisa.gql.pgq import for_reader, rewrite
from provisa.transpiler.transpile import transpile
from tests.sql_text import statement_tree
from tests.unit import graph_table_model as model
from tests.unit import published_graphs as published
from tests.unit import test_declared_graph_rows as shop
from tests.unit.test_graph_table_rows import _SAME, _graph

pytestmark = [pytest.mark.integration]

#: Every statement with the joins by hand: over the registered model, and over graphs declared on it.
_SAID = {form: (_graph(said[0]), said[1]) for form, said in _SAME.items()} | {
    f"declared: {form}": (shop._graph(body), by_hand)
    for form, (body, by_hand) in shop._SAME.items()
}

#: An ontology Class is a derived view of the server's, which no engine holds here.
_FORMS = [form for form in _SAID if form != "an ontology Class"]


@pytest.fixture(scope="module")
def served():
    return _served(model.state(graphs=(shop.SHOP,)))


def _served(st) -> tuple:
    ctx = st.contexts[model.ROLE]
    graph = CypherLabelMap.from_schema(ctx, ["*"], all_tables=st.tables)
    return graph, ctx, st.class_tables.values(), for_reader(st, ["*"])


@pytest.fixture
def published_served(monkeypatch):
    published.install(monkeypatch)
    return _served(published.state())


def _written(served, said: tuple[str, str], prefix: str, dialect: str) -> tuple[str, str]:
    """The pattern and the joins by hand, each for ``dialect`` over the schemas of ``prefix``."""
    pattern, by_hand = said
    graph = statement_tree(pattern)
    assert rewrite(graph, *served)
    both = []
    for tree in (graph, statement_tree(by_hand)):
        for table in tree.find_all(exp.Table):
            table.set("db", exp.to_identifier(prefix + table.db, quoted=True))
        both.append(transpile(tree, dialect, generated=False))
    return both[0], both[1]


def _statements(
    prefix: str, kinds: dict[str, str], more: str = "", holder: str = "SCHEMA"
) -> list[str]:
    """What makes the model's tables, by the names SQL serves them under, with their rows."""
    made = [
        f'CREATE {holder} "{prefix}{d}"' for d in dict.fromkeys(t[1] for t in model.TABLES.values())
    ]
    for table_id, (_source, domain, name, columns, _rows) in model.TABLES.items():
        table = f'"{prefix}{domain}".{name}'
        listed = ", ".join(f"{alias or column} {kinds[kind]}" for column, kind, alias in columns)
        made.append(f"CREATE TABLE {table} ({listed}){more}")
        rows = ", ".join(
            "("
            + ", ".join(
                "NULL" if v is None else str(v) if isinstance(v, int) else f"'{v}'"
                for v in row.values()
            )
            + ")"
            for row in model.rows_of(table_id)
        )
        made.append(f"INSERT INTO {table} VALUES {rows}")
    return made


def _in_order(rows: list[Any]) -> list[tuple]:
    return sorted((tuple(row) for row in rows), key=repr)


def _same(rows: Any, served, prefix: str, dialect: str, said: dict | None = None) -> None:
    for form, statements in (said or {f: _SAID[f] for f in _FORMS}).items():
        graph, by_hand = _written(served, statements, prefix, dialect)
        answered = _in_order(rows(graph))
        assert answered == _in_order(rows(by_hand)), form
        assert answered or "against" in form or "1 = 0" in statements[1], form


_SQL_KINDS = {"integer": "integer", "varchar": "varchar"}


def _on_duckdb(served, said: dict | None) -> None:
    con = duckdb.connect()
    for statement in _statements("", _SQL_KINDS):
        con.execute(statement)
    _same(lambda sql: con.execute(sql).fetchall(), served, "", "duckdb", said)


def _on_postgresql(pg_dsn: str, served, said: dict | None) -> None:
    import psycopg2

    prefix = f"g{uuid.uuid4().hex[:8]}_"
    con = psycopg2.connect(pg_dsn)
    try:
        with con.cursor() as cursor:  # one transaction, never committed
            for statement in _statements(prefix, _SQL_KINDS):
                cursor.execute(statement)

            def rows(sql: str) -> list[tuple]:
                cursor.execute(sql)
                return cursor.fetchall()

            _same(rows, served, prefix, "postgres", said)
    finally:
        con.rollback()
        con.close()


def _on_clickhouse(served, said: dict | None) -> None:
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    prefix = f"g{uuid.uuid4().hex[:8]}_"
    kinds = {"integer": "Nullable(Int32)", "varchar": "Nullable(String)"}
    try:
        for statement in _statements(prefix, kinds, " ENGINE = Memory", "DATABASE"):
            client.command(statement)
        _same(lambda sql: client.query(sql).result_rows, served, prefix, "clickhouse", said)
    finally:
        for domain in dict.fromkeys(t[1] for t in model.TABLES.values()):
            client.command(f'DROP DATABASE IF EXISTS "{prefix}{domain}"')


def test_on_duckdb(served):
    _on_duckdb(served, None)


def test_on_postgresql(docker_postgres, pg_dsn, served):
    _on_postgresql(pg_dsn, served, None)


@pytest.mark.requires_clickhouse
def test_on_clickhouse(served):
    _on_clickhouse(served, None)


def test_the_published_graphs_on_duckdb(published_served):
    _on_duckdb(published_served, published.SAME)


def test_the_published_graphs_on_postgresql(docker_postgres, pg_dsn, published_served):
    _on_postgresql(pg_dsn, published_served, published.SAME)


@pytest.mark.requires_clickhouse
def test_the_published_graphs_on_clickhouse(published_served):
    _on_clickhouse(published_served, published.SAME)
