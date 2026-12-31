# Copyright (c) 2026 Kenneth Stott
# Canary: 8c3f1a72-5d4e-4b09-9e61-a2f7d03b5c84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SPARQL source read live by Provisa's Rust worker against the isolated Fuseki of the test
stack (REQ-2491): each read's filters, order and limit pushed into the query it sends, and the
statement applied to its rows answering what the same statement answers applied to every row the
API caller reads of the table's own SELECT."""

# Requirements: REQ-2491, REQ-2490

from __future__ import annotations

import asyncio
import os
from dataclasses import replace

import duckdb
import pytest

from provisa.api_source.models import ApiColumn, ApiColumnType, ApiEndpoint
from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.sparql import code_source as sc

pytestmark = [pytest.mark.integration, pytest.mark.requires_sparql]

_ENDPOINT_URL = f"http://localhost:{os.environ.get('FUSEKI_PORT', '3030')}/provisa"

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
_ALL = [c.name for c in _COLUMNS]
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


@pytest.fixture
def worker(tmp_path):
    config = sc.configured("fuseki", _ENDPOINT_URL, None, [_ENDPOINT])
    sc.write_code(tmp_path, config)
    code = sc.SparqlCode.load(tmp_path)
    manifest = code.manifest()
    command = code.host_command(tmp_path, manifest)
    grant = services.ServiceGrant(org_id="acme", source_id="fuseki", secrets={}, admin_db=None)
    started = w.Worker("fuseki", "0" * 64, replace(command, services=grant))
    started.start()
    yield started, code, manifest
    started.stop()


def _through_worker(worker, **given) -> tuple[str, list[dict]]:
    from provisa.codesource.arrow_rows import row_schema, schema_text

    started, code, manifest = worker
    context = {"filters": [], "order_by": [], "limit": None, "columns": _ALL, **given}
    export = manifest.export("co")
    batches = started.rows(
        "co",
        "table",
        [],
        [],
        schema=schema_text(row_schema(manifest, export)),
        takes=export.takes,
        context=context,
    )
    return code.read_context("co", context)["query"], [r for b in batches for r in b]


def _every_row() -> list[dict]:
    """Every row of the table's own SELECT, as the API caller reads a SPARQL table."""
    from provisa.api_source.caller import answer_rows, call_api
    from provisa.sparql.source import (
        SparqlSourceConfig,
        build_api_source,
        build_endpoint,
        sparql_headers,
    )

    cfg = SparqlSourceConfig(source_id="fuseki", endpoint_url=_ENDPOINT_URL)
    source = build_api_source(cfg)
    table = build_endpoint(cfg, "co", _TEMPLATE, _COLUMNS)

    async def run() -> list[dict]:
        answer = await call_api(
            table, {"query": _TEMPLATE}, source.base_url, None, source_headers=sparql_headers()
        )
        return answer_rows(table, answer)[0]

    return asyncio.run(run())


def _answer(sql: str, rows: list[dict]) -> list[tuple]:
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE co (name VARCHAR, employees BIGINT, founded DATE)")
        con.executemany(
            "INSERT INTO co VALUES (?, ?, ?)",
            [(r.get("name"), r.get("employees"), r.get("founded")) for r in rows],
        )
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_every_row_is_the_api_callers(worker):
    query, rows = _through_worker(worker)
    assert query == _TEMPLATE
    assert sorted(rows, key=lambda r: r["name"]) == sorted(_every_row(), key=lambda r: r["name"])


@pytest.mark.parametrize(
    ("sql", "given", "fetched"),
    [
        (
            "SELECT name, employees FROM co ORDER BY employees DESC NULLS FIRST LIMIT 3",
            {
                "columns": ["name", "employees"],
                "order_by": [{"column": "employees", "descending": True, "nulls_first": True}],
                "limit": 3,
            },
            3,
        ),
        (
            "SELECT name FROM co WHERE employees >= 20 ORDER BY employees LIMIT 2",
            {
                "columns": ["name", "employees"],
                "filters": [{"column": "employees", "op": "gte", "value": 20}],
                "order_by": [{"column": "employees", "descending": False, "nulls_first": False}],
                "limit": 2,
            },
            2,
        ),
        (
            "SELECT name, founded FROM co ORDER BY founded DESC NULLS LAST LIMIT 2",
            {
                "columns": ["name", "founded"],
                "order_by": [{"column": "founded", "descending": True, "nulls_first": False}],
                "limit": 2,
            },
            2,
        ),
    ],
)
def test_a_pushed_read_answers_the_statement_as_every_row_does(worker, sql, given, fetched):
    query, rows = _through_worker(worker, **given)
    assert "ORDER BY" in query and "LIMIT" in query, query
    assert len(rows) == fetched, query
    assert _answer(sql, rows) == _answer(sql, _every_row()), query
