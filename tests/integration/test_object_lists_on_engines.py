# Copyright (c) 2026 Kenneth Stott
# Canary: 94973230-0cde-451f-bfb4-6b4fc85a977e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1929 on real servers: a group's nodes answer the selected fields of each item of a column that
holds a list of objects, and of the object where it holds one, on PostgreSQL and Trino, by the values
of tests/unit/test_object_column_types.py."""

# Requirements: REQ-1408, REQ-1929

from __future__ import annotations

import json
import os

import psycopg2
import psycopg2.extras
import pytest

from provisa.executor.result import QueryResult
from provisa.transpiler.transpile import transpile, transpile_to_trino
from tests.unit import test_object_lists_in_cypher as in_cypher
from tests.unit.test_nl_object_column_every_language import _ROLE
from tests.unit.test_object_column_types import _VALUES, _listed_statement, _nodes, names

pytestmark = [pytest.mark.integration]

__all__ = ["names"]  # the naming the statement is compiled by, a fixture


def _statement() -> tuple:
    """The compiled statement, and its text reading a table this session alone holds."""
    compiled = _listed_statement()
    held = '"public"."employees"'
    assert held in compiled.sql
    return compiled, compiled.sql.replace(held, "employees")


def _held(value: object) -> str:
    return "NULL" if value is None else "'" + json.dumps(value) + "'"


@pytest.mark.parametrize("held,read", _VALUES)
@pytest.mark.parametrize("column_type", ["jsonb", "json"])
def test_on_postgresql(docker_postgres, held, read, column_type):
    compiled, sql = _statement()
    con = psycopg2.connect(
        host=docker_postgres["host"],
        port=docker_postgres["port"],
        dbname=os.environ.get("PG_DATABASE", "provisa"),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
    )
    try:
        cur = con.cursor()
        cur.execute(
            f"CREATE TEMP TABLE employees (id integer, department text, contact {column_type})"
        )
        cur.execute(f"INSERT INTO employees VALUES (1, 'care', {_held(held)})")
        cur.execute(transpile(sql, "postgres", generated=True))
        found = QueryResult(cur.fetchall(), [c.column for c in compiled.columns])
    finally:
        con.close()
    assert _nodes(found, compiled) == [read]


@pytest.mark.requires_trino
@pytest.mark.parametrize("held,read", _VALUES)
def test_on_trino(trino_conn, held, read):
    compiled, sql = _statement()
    said = "CAST(NULL AS JSON)" if held is None else f"JSON_PARSE({_held(held)})"
    rows = f"WITH employees (id, department, contact) AS (VALUES (1, 'care', {said})) "
    cursor = trino_conn.cursor()
    cursor.execute(rows + transpile_to_trino(sql, generated=True))
    found = QueryResult(cursor.fetchall(), [c.column for c in compiled.columns])
    assert _nodes(found, compiled) == [read]


# -- the Cypher generated from a GraphQL read ---------------------------------------------------------


#: Each value with what a role reads of it: the role that is hidden fields and, of a value with no
#: field to select, the one served every field too.
_CYPHER_VALUES = [
    *(pytest.param(_ROLE, *value.values, id=str(value.id)) for value in in_cypher.VALUES),
    *(
        pytest.param(role, value.values[0], value.values[at], id=f"{value.id}, {role}")
        for value in in_cypher.NEITHER
        for at, role in ((1, in_cypher.WHOLE), (2, _ROLE))
    ),
]


def _cypher_statement(place: str, role: str) -> tuple:
    """The SQL of the Cypher generated from ``role``'s read at ``place``, its tables this session's,
    and the answer's variables."""
    found = in_cypher.surface(role)
    sql, variables = in_cypher.cypher_sql(
        found, in_cypher.generated_cypher(found, in_cypher.READS[place])
    )
    assert '"public"."employees"' in sql
    return sql.replace('"public"."', '"'), variables


def _literal(held: object) -> str:
    text = in_cypher.said(held)
    return "NULL" if text is None else f"'{text}'"


@pytest.mark.parametrize("role,held,read", _CYPHER_VALUES)
@pytest.mark.parametrize("place", in_cypher.READS)
@pytest.mark.parametrize("column_type", ["jsonb", "json"])
def test_the_generated_cypher_on_postgresql(docker_postgres, place, role, held, read, column_type):
    sql, variables = _cypher_statement(place, role)
    con = psycopg2.connect(
        host=docker_postgres["host"],
        port=docker_postgres["port"],
        dbname=os.environ.get("PG_DATABASE", "provisa"),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
    )
    # As Provisa's own driver reads them: the JSON's text, which its answer is decoded from.
    psycopg2.extras.register_default_json(con, loads=str)
    psycopg2.extras.register_default_jsonb(con, loads=str)
    try:
        cur = con.cursor()
        cur.execute(
            f"CREATE TEMP TABLE employees (id integer, department text, contact {column_type})"
        )
        cur.execute("CREATE TEMP TABLE pets (id integer, species text, employee_id integer)")
        cur.execute(f"INSERT INTO employees VALUES (1, 'care', {_literal(held)})")
        cur.execute("INSERT INTO pets VALUES (7, 'cat', 1)")
        cur.execute(transpile(sql, "postgres", generated=True))
        assert cur.description is not None
        columns = [d[0] for d in cur.description]
        (row,) = cur.fetchall()
    finally:
        con.close()
    assert in_cypher.contact_of(columns, row, variables) == read


@pytest.mark.requires_trino
@pytest.mark.parametrize("role,held,read", _CYPHER_VALUES)
@pytest.mark.parametrize("place", in_cypher.READS)
def test_the_generated_cypher_on_trino(trino_conn, place, role, held, read):
    sql, variables = _cypher_statement(place, role)
    value = "CAST(NULL AS JSON)" if held is None else f"JSON_PARSE({_literal(held)})"
    written = transpile_to_trino(sql, generated=True)
    assert not written.upper().startswith("WITH")
    cursor = trino_conn.cursor()
    cursor.execute(
        f"WITH employees (id, department, contact) AS (VALUES (1, 'care', {value})), "
        f"pets (id, species, employee_id) AS (VALUES (7, 'cat', 1)) {written}"
    )
    (row,) = cursor.fetchall()
    columns = [d[0] for d in cursor.description]
    assert in_cypher.contact_of(columns, tuple(row), variables) == read
