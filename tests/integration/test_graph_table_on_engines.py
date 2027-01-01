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
from provisa.gql.pgq import rewrite
from provisa.transpiler.transpile import transpile
from tests.sql_text import statement_tree
from tests.unit import graph_table_model as model
from tests.unit.test_graph_table_rows import _SAME, _graph

pytestmark = [pytest.mark.integration]

#: An ontology Class is a derived view of the server's, which no engine holds here.
_FORMS = [form for form in _SAME if form != "an ontology Class"]


@pytest.fixture(scope="module")
def served():
    st = model.state()
    ctx = st.contexts[model.ROLE]
    graph = CypherLabelMap.from_schema(ctx, ["*"], all_tables=st.tables)
    return graph, ctx, st.class_tables.values()


def _written(served, form: str, prefix: str, dialect: str) -> tuple[str, str]:
    """The pattern and the joins by hand, each for ``dialect`` over the schemas of ``prefix``."""
    pattern, by_hand, _cypher = _SAME[form]
    graph = statement_tree(_graph(pattern))
    assert rewrite(graph, *served)
    said = []
    for tree in (graph, statement_tree(by_hand)):
        for table in tree.find_all(exp.Table):
            table.set("db", exp.to_identifier(prefix + table.db, quoted=True))
        said.append(transpile(tree, dialect, generated=False))
    return said[0], said[1]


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


def _same(rows: Any, served, prefix: str, dialect: str) -> None:
    for form in _FORMS:
        graph, by_hand = _written(served, form, prefix, dialect)
        answered = _in_order(rows(graph))
        assert answered == _in_order(rows(by_hand)), form
        assert answered or "against" in form, form


_SQL_KINDS = {"integer": "integer", "varchar": "varchar"}


def test_on_duckdb(served):
    con = duckdb.connect()
    for statement in _statements("", _SQL_KINDS):
        con.execute(statement)
    _same(lambda sql: con.execute(sql).fetchall(), served, "", "duckdb")


def test_on_postgresql(docker_postgres, pg_dsn, served):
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

            _same(rows, served, prefix, "postgres")
    finally:
        con.rollback()
        con.close()


@pytest.mark.requires_clickhouse
def test_on_clickhouse(served):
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
        _same(lambda sql: client.query(sql).result_rows, served, prefix, "clickhouse")
    finally:
        for domain in dict.fromkeys(t[1] for t in model.TABLES.values()):
            client.command(f'DROP DATABASE IF EXISTS "{prefix}{domain}"')
