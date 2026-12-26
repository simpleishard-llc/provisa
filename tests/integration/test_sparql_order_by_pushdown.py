# Copyright (c) 2026 Kenneth Stott
# Canary: 4f2c8a61-93d7-4b5e-a0c2-7e1d6b9f3a58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement's ORDER BY and LIMIT pushed into a SPARQL table's query answer the same rows as
the table's query unpushed (REQ-2490).

Against the isolated Fuseki of the test stack: a table whose SELECT holds six rows, one with no
employees and one with no founding date, every sort key unique. Each statement is answered twice
-- from the rows of the narrowed query the endpoint is sent, and from every row of the table's own
query -- with the statement itself applied to the rows in DuckDB both times. The endpoint sends
no more rows than the statement's OFFSET and LIMIT, and the two answers are the same rows in the
same order.
"""

# Requirements: REQ-2490

from __future__ import annotations

import os

import duckdb
import httpx
import pytest
import sqlglot

from provisa.api_source.flattener import flatten_response
from provisa.api_source.models import ApiColumn, ApiColumnType, ApiEndpoint
from provisa.sparql.pushdown import QUERY_ARG, pushed_arguments

pytestmark = [pytest.mark.integration, pytest.mark.requires_sparql, pytest.mark.asyncio]

_ENDPOINT_URL = f"http://localhost:{os.environ.get('FUSEKI_PORT', '3030')}/provisa"
# Fuseki shares the integration stack with a dozen other services (test_sparql_exec's timeout).
_TIMEOUT = 30.0

_TEMPLATE = """PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
SELECT ?name ?employees ?founded WHERE {
  VALUES (?name ?employees ?founded) {
    ("a" 30 "1990-01-02"^^xsd:date)
    ("b" 10 "2001-05-06"^^xsd:date)
    ("c" UNDEF "1985-07-08"^^xsd:date)
    ("d" 50 UNDEF)
    ("e" 20 "2010-12-31"^^xsd:date)
    ("f" 40 "1999-03-04"^^xsd:date)
  }
}"""
_COLUMNS = [
    ApiColumn(name="name", type=ApiColumnType.string),
    ApiColumn(name="employees", type=ApiColumnType.integer),
    ApiColumn(name="founded", type=ApiColumnType.date),
]
_ENDPOINT = ApiEndpoint(
    source_id="fuseki",
    path="/provisa",
    method="POST",
    table_name="co",
    columns=_COLUMNS,
    body_encoding="form",
    query_template=_TEMPLATE,
    response_normalizer="sparql_bindings",
)


async def _rows(query: str) -> list[dict]:
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            _ENDPOINT_URL,
            data={"query": query},
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/sparql-results+json",
            },
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
    return flatten_response(resp.json(), None, _COLUMNS, "sparql_bindings")


def _answer(sql: str, rows: list[dict]) -> list[tuple]:
    """``sql`` (PostgreSQL's) applied to ``rows`` as the table ``s.co``, in DuckDB."""
    con = duckdb.connect()
    try:
        con.execute("CREATE SCHEMA s")
        con.execute("CREATE TABLE s.co (name VARCHAR, employees BIGINT, founded DATE)")
        con.executemany(
            "INSERT INTO s.co VALUES (?, ?, ?)",
            [(r["name"], r["employees"], r["founded"]) for r in rows],
        )
        return con.execute(sqlglot.transpile(sql, read="postgres", write="duckdb")[0]).fetchall()
    finally:
        con.close()


@pytest.mark.parametrize(
    ("sql", "fetched"),
    [
        ("SELECT name, employees FROM s.co ORDER BY employees DESC LIMIT 3", 3),
        ("SELECT name, employees FROM s.co ORDER BY employees LIMIT 3", 3),
        ("SELECT name FROM s.co ORDER BY employees LIMIT 2 OFFSET 2", 4),
        ("SELECT name, founded FROM s.co ORDER BY founded DESC LIMIT 3", 3),
        ("SELECT name, founded FROM s.co ORDER BY founded NULLS FIRST LIMIT 2", 2),
        ("SELECT name FROM s.co WHERE employees >= 20 ORDER BY employees DESC LIMIT 2", 2),
        ("SELECT employees AS staff FROM s.co ORDER BY 1 DESC NULLS LAST LIMIT 4", 4),
    ],
)
async def test_a_pushed_sort_and_limit_answer_the_same_rows(sql, fetched):
    tree = sqlglot.parse_one(sql, read="postgres")
    narrowed = pushed_arguments(_ENDPOINT, tree, "co")[QUERY_ARG]
    assert "ORDER BY" in narrowed and "LIMIT" in narrowed, narrowed
    pushed = await _rows(narrowed)
    assert len(pushed) == fetched, narrowed
    every = await _rows(_TEMPLATE)
    assert len(every) == 6
    assert _answer(sql, pushed) == _answer(sql, every), narrowed
