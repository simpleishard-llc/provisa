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
import pytest

from provisa.executor.result import QueryResult
from provisa.transpiler.transpile import transpile, transpile_to_trino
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
