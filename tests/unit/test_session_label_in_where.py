# Copyright (c) 2026 Kenneth Stott
# Canary: 9aaf4cfe-9f94-4eae-924e-464d2a6e3c21
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""In a graph session holding no relationship, a label the session gives a node is found by a
label test in WHERE as by the label in the pattern, as in Neo4j (REQ-2176): MATCH (n) WHERE
n:Starred finds the nodes MATCH (n:Starred) finds, on DuckDB and on PostgreSQL, whether the label
is on a session node or on a model row, and for two labels at once."""

# Requirements: REQ-2176

from __future__ import annotations

from dataclasses import replace
from typing import Any

import psycopg
import pytest
import sqlglot
from psycopg.rows import dict_row
from sqlglot import exp

from provisa.cypher.parser import parse_cypher
from provisa.ephemeral import seam
from provisa.gql.assembler import assemble_rows, to_serializable
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile
from tests.unit.ephemeral_harness import Session

pytestmark = pytest.mark.unit

_COLUMNS = {"id": "integer", "name": "text"}
_MODEL = {"Person": (_COLUMNS, "(1, 'Ada'), (2, 'Bo')")}

#: Each case: the statements that give the labels, the label test in WHERE, the labels in the
#: pattern, and the nodes both find.
CASES = {
    "a session node": (
        ["CREATE (:P {name: 'x'})", "MATCH (n:P) SET n:Starred"],
        "n:Starred",
        "Starred",
        ["e:1"],
    ),
    "a model row": (
        ["MATCH (m:Sales:Person) WHERE m.id = 1 SET m:Starred"],
        "n:Starred",
        "Starred",
        ["Sales:Person|1"],
    ),
    "two labels": (
        [
            "CREATE (:P {name: 'x'}), (:P {name: 'y'})",
            "MATCH (n:P) WHERE n.name = 'x' SET n:Starred:Gold",
            "MATCH (n:P) WHERE n.name = 'y' SET n:Starred",
            "MATCH (m:Sales:Person) WHERE m.id = 1 SET m:Starred:Gold",
            "MATCH (m:Sales:Person) WHERE m.id = 2 SET m:Gold",
        ],
        "n:Starred:Gold",
        "Starred:Gold",
        ["Sales:Person|1", "e:1"],
    ),
    "two labels as two tests": (
        [
            "CREATE (:P {name: 'x'}), (:P {name: 'y'})",
            "MATCH (n:P) WHERE n.name = 'x' SET n:Starred:Gold",
            "MATCH (n:P) WHERE n.name = 'y' SET n:Starred",
            "MATCH (m:Sales:Person) WHERE m.id = 1 SET m:Starred:Gold",
            "MATCH (m:Sales:Person) WHERE m.id = 2 SET m:Gold",
        ],
        "n:Starred AND n:Gold",
        "Starred:Gold",
        ["Sales:Person|1", "e:1"],
    ),
}


@pytest.fixture
def session(monkeypatch) -> Session:
    """A session over a model whose one table, Person, is in the domain Sales."""
    s = Session(monkeypatch, _MODEL)
    nodes = {
        k: replace(n, label=f"Sales:{k}", domain_label="Sales", domain_id="sales")
        for k, n in s.model.nodes.items()
    }
    s.model = CypherLabelMap(
        nodes=nodes,
        relationships=s.model.relationships,
        aliases=s.model.aliases,
        nodes_by_table={k: [k] for k in nodes},
        domains={"Sales": list(nodes)},
    )
    return s


def _found(rows: list[dict]) -> list[str]:
    return sorted(r["n"]["id"] for r in rows)


def _forms(test: str, labels: str) -> tuple[str, str]:
    return f"MATCH (n) WHERE {test} RETURN n", f"MATCH (n:{labels}) RETURN n"


@pytest.mark.parametrize("case", CASES)
def test_duckdb_finds_a_session_label_in_where_as_in_the_pattern(session, case):
    statements, test, labels, found = CASES[case]
    for statement in statements:
        session.run(statement)
    in_where, in_pattern = _forms(test, labels)
    assert _found(session.answer(in_pattern)) == found
    assert _found(session.answer(in_where)) == found


# -- PostgreSQL ------------------------------------------------------------------------------------

_SCHEMA = "session_label_in_where"


@pytest.fixture
def pg(embedded_postgres):
    """A schema of this test's own on a real PostgreSQL, dropped after it."""
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True, row_factory=dict_row) as conn:
        conn.execute(f"CREATE SCHEMA {_SCHEMA}".encode())
        conn.execute(f"SET search_path TO {_SCHEMA}".encode())
        yield conn
        conn.execute(f"DROP SCHEMA {_SCHEMA} CASCADE".encode())


def _copy_tables(session: Session, conn: Any) -> None:
    """The session's tables and the model's, as they are in its DuckDB, into the test's schema."""
    kinds = {"VARCHAR": "text", "VARCHAR[]": "text[]", "DOUBLE": "double precision"}
    tables = session.duck.execute(
        "SELECT schema_name, table_name FROM duckdb_tables() WHERE NOT temporary"
    ).fetchall()
    for schema, table in tables:
        columns = session.duck.execute(
            "SELECT column_name, data_type FROM duckdb_columns() "
            "WHERE schema_name = ? AND table_name = ? ORDER BY column_index",
            [schema, table],
        ).fetchall()
        ddl = ", ".join(f'"{c}" {kinds.get(t, t)}' for c, t in columns)
        conn.execute(f'CREATE TABLE "{table}" ({ddl})'.encode())
        marks = ", ".join("%s" for _ in columns)
        for row in session.duck.execute(f'SELECT * FROM "{schema}"."{table}"').fetchall():
            conn.execute(f'INSERT INTO "{table}" VALUES ({marks})'.encode(), row)


def _pg_answer(session: Session, conn: Any, query: str) -> list[dict]:
    lm = seam.label_map(session.model, session.session)
    kinds = cypher_to_sql(parse_cypher(query, lm), lm, {})[2]
    sql = transpile(session.sql(query), "postgres", generated=True, json_build_object=True)
    tree = sqlglot.parse_one(sql, read="postgres")
    for table in tree.find_all(exp.Table):
        # The model's table is in the test's schema beside the session's.
        table.set("catalog", None)
        table.set("db", None)
    rows = conn.execute(tree.sql(dialect="postgres").encode()).fetchall()
    held = [to_serializable(r, keep_values=True) for r in assemble_rows(rows, kinds)]
    return seam.answered(held, session.session)


@pytest.mark.parametrize("case", CASES)
def test_postgresql_finds_a_session_label_in_where_as_in_the_pattern(session, pg, case):
    statements, test, labels, found = CASES[case]
    for statement in statements:
        session.run(statement)
    _copy_tables(session, pg)
    in_where, in_pattern = _forms(test, labels)
    assert _found(_pg_answer(session, pg, in_pattern)) == found
    assert _found(_pg_answer(session, pg, in_where)) == found
