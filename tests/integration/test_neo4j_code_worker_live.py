# Copyright (c) 2026 Kenneth Stott
# Canary: 4d8a1f62-7c3e-4b95-a0d7-e2b6c9f4a318
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Neo4j source's built-in code read by Provisa's Rust worker against a real Neo4j
(the ``test`` instance's, ``requires_neo4j``), in parity with the API caller (REQ-2491).

Each case is a registered Cypher and a read of it: the worker runs the compiled read (the Cypher
as a subquery, the pushed filters, order and limit after it), the API caller runs the Cypher as
registered, and the statement's own conditions are applied to both, as the engine applies them to
a code function's rows. The answers are the same, value for value, and the worker is sent only
the rows a pushed filter keeps. Neo4j runs every wrapped form, so a form it refuses fails here:
a date property registered as text, a UNION, an inner ORDER BY with LIMIT, an unaliased RETURN."""

# Requirements: REQ-2491, REQ-1668

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from provisa.api_source.caller import answer_rows, call_api
from provisa.api_source.models import ApiColumn, ApiColumnType
from provisa.neo4j import code_source as nc
from provisa.neo4j.source import Neo4jSourceConfig, build_endpoint
from tests.neo4j_worker import SOURCE

pytestmark = [pytest.mark.integration, pytest.mark.requires_neo4j]

_LABEL = f"ItestPerson{uuid.uuid4().hex[:8]}"
_COMPANY = f"ItestCompany{uuid.uuid4().hex[:8]}"


def _base() -> str:
    return f"http://localhost:{os.environ.get('NEO4J_HTTP_PORT', '7474')}"


def _run(statement: str, parameters: dict | None = None) -> dict:
    response = httpx.post(
        f"{_base()}/db/neo4j/tx/commit",
        json={"statements": [{"statement": statement, "parameters": parameters or {}}]},
        timeout=30,
    )
    response.raise_for_status()
    answer = response.json()
    assert not answer["errors"], answer["errors"]
    return answer


@pytest.fixture(scope="module")
def graph():
    """People and companies under this run's own labels, removed at the end."""
    people = [
        {"name": "Ann", "age": 34, "score": 1.5, "born": "1990-01-02", "tags": ["a", "b"]},
        {"name": "Bob", "age": 41, "score": 2.0, "born": "1985-12-31", "tags": []},
        {"name": "Cy", "age": 7, "score": None, "born": None, "tags": ["c"]},
        {"name": "Dee", "age": None, "score": 3.25, "born": "2001-07-04", "tags": None},
        {"name": "Eve", "age": 29, "score": 0.5, "born": "1995-03-15", "tags": ["e"]},
    ]
    _run(
        f"UNWIND $people AS p CREATE (n:{_LABEL}) SET n.name = p.name, n.age = p.age, "
        "n.score = p.score, n.tags = p.tags, "
        "n.born = CASE WHEN p.born IS NULL THEN null ELSE date(p.born) END, "
        "n.seen = datetime('2024-01-02T03:04:05.678Z')",
        {"people": people},
    )
    _run(f"UNWIND ['Acme', 'Bolt'] AS c CREATE (:{_COMPANY} {{name: c}})")
    try:
        yield
    finally:
        _run(f"MATCH (n) WHERE n:{_LABEL} OR n:{_COMPANY} DETACH DELETE n")


@pytest.fixture
def worker(tmp_path, graph):
    from tests.neo4j_worker import Read, Served

    started: list[Any] = []

    def start(query: str, typed: list[tuple[str, ApiColumnType]]):
        served = Served(url=_base())
        tables = {"people": nc.table_of(_endpoint(query, typed))}
        started.append(Read(tmp_path / f"code{len(started)}", served, tables, database="neo4j"))
        return started[-1]

    yield start
    for one in started:
        one.stop()


def _endpoint(query: str, typed: list[tuple[str, ApiColumnType]]):
    cfg = Neo4jSourceConfig(source_id=SOURCE, host="localhost", port=0, database="neo4j")
    return build_endpoint(cfg, "people", query, [ApiColumn(name=n, type=t) for n, t in typed])


def _python_rows(query: str, typed: list[tuple[str, ApiColumnType]]) -> list[dict]:
    endpoint = _endpoint(query, typed)
    answer = asyncio.run(call_api(endpoint, {}, _base()))
    rows, cut = answer_rows(endpoint, answer, json_values=True)
    assert cut is None
    return rows


def _as_python(row: dict) -> dict:
    return {
        k: v.astimezone(timezone.utc).replace(tzinfo=None) if isinstance(v, datetime) else v
        for k, v in row.items()
    }


_OPS = {
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
    "in": lambda a, b: a in b,
}


def _statement(rows: list[dict], context: dict) -> list[dict]:
    """The statement's conditions, order and limit applied to ``rows``, as the engine applies
    them to a code function's rows (SQL: a comparison with null keeps no row; nulls placed as
    each key says)."""
    kept = [
        r
        for r in rows
        if all(
            r[f["column"]] is not None and _OPS[f["op"]](r[f["column"]], f["value"])
            for f in context["filters"]
        )
    ]
    for key in reversed(context["order_by"]):
        column, descending = key["column"], key["descending"]
        present = sorted(
            (r for r in kept if r[column] is not None), key=lambda r: r[column], reverse=descending
        )
        absent = [r for r in kept if r[column] is None]
        kept = absent + present if key["nulls_first"] else present + absent
    if context["limit"] is not None:
        kept = kept[: context["limit"]]
    return [{c: r[c] for c in context["columns"]} for r in kept]


TYPED = [
    ("name", ApiColumnType.string),
    ("age", ApiColumnType.integer),
    ("score", ApiColumnType.number),
    ("born", ApiColumnType.string),  # a Cypher date, which the HTTP API answers as text
    ("seen", ApiColumnType.timestamp),
    ("tags", ApiColumnType.jsonb),
]


def _people() -> str:
    return (
        f"MATCH (p:{_LABEL}) RETURN p.name AS name, p.age AS age, p.score AS score, "
        "p.born AS born, p.seen AS seen, p.tags AS tags"
    )


def _context(**given) -> dict:
    return {"filters": [], "order_by": [], "limit": None, "columns": [n for n, _ in TYPED], **given}


CASES = {
    "as registered": _context(),
    "numbers compared": _context(
        filters=[
            {"column": "age", "op": "gte", "value": 29},
            {"column": "score", "op": "lt", "value": 3},
        ]
    ),
    "text equality and membership": _context(
        filters=[
            {"column": "name", "op": "in", "value": ["Ann", "Bob", "Zed"]},
            {"column": "name", "op": "ne", "value": "Bob"},
        ]
    ),
    "a date as text": _context(filters=[{"column": "born", "op": "eq", "value": "1990-01-02"}]),
    "ordered and limited": _context(
        columns=["name", "age"],
        filters=[{"column": "age", "op": "gt", "value": 0}],
        order_by=[{"column": "age", "descending": True, "nulls_first": True}],
        limit=2,
    ),
    "a limit alone": _context(
        order_by=[{"column": "score", "descending": False, "nulls_first": False}], limit=3
    ),
    "an order neo4j gives otherwise": _context(
        order_by=[{"column": "age", "descending": False, "nulls_first": True}], limit=2
    ),
    "a count of rows": _context(columns=[]),
}


@pytest.mark.parametrize("case", list(CASES), ids=list(CASES))
def test_the_worker_answers_as_the_api_caller(worker, case):
    context = CASES[case]
    query = _people()
    read = worker(query, TYPED)
    by_worker = [_as_python(r) for r in read.all_rows("people", **context)]
    expected = _statement(_python_rows(query, TYPED), context)
    answered = _statement(by_worker, context)
    if context["order_by"]:
        assert answered == expected
    else:
        key = repr
        assert sorted(answered, key=key) == sorted(expected, key=key)


def test_a_pushed_filter_is_applied_by_neo4j(worker):
    read = worker(_people(), TYPED)
    rows = read.all_rows("people", **_context(filters=[{"column": "age", "op": "gt", "value": 30}]))
    assert sorted(r["name"] for r in rows) == ["Ann", "Bob"]


def test_a_union_and_an_inner_order_and_limit_run_wrapped(worker):
    query = (
        f"MATCH (p:{_LABEL}) RETURN p.name AS name ORDER BY name LIMIT 2 "
        f"UNION MATCH (c:{_COMPANY}) RETURN c.name AS name"
    )
    typed = [("name", ApiColumnType.string)]
    context = {
        "filters": [{"column": "name", "op": "ne", "value": "Acme"}],
        "order_by": [],
        "limit": None,
        "columns": ["name"],
    }
    rows = worker(query, typed).all_rows("people", **context)
    assert sorted(r["name"] for r in rows) == ["Ann", "Bob", "Bolt"]
    assert sorted(r["name"] for r in _statement(_python_rows(query, typed), context)) == [
        "Ann",
        "Bob",
        "Bolt",
    ]


def test_an_unaliased_return_is_read_as_registered(worker):
    query = f"MATCH (p:{_LABEL}) RETURN p.name"
    typed = [("p.name", ApiColumnType.string)]
    context = {
        "filters": [{"column": "p.name", "op": "eq", "value": "Cy"}],
        "order_by": [],
        "limit": 1,
        "columns": ["p.name"],
    }
    rows = worker(query, typed).all_rows("people", **context)
    assert len(rows) == 5  # nothing pushed: every row, the statement filters them
    assert _statement(rows, context) == [{"p.name": "Cy"}]


def test_a_bad_cypher_is_refused_with_neo4js_code(worker):
    from provisa.codesource import worker as w

    query = f"MATCH (p:{_LABEL}) RETRN p.name AS name"
    read = worker(query, [("name", ApiColumnType.string)])
    with pytest.raises(w.CodeFailed, match="Neo.ClientError.Statement.SyntaxError"):
        read.all_rows("people", filters=[{"column": "name", "op": "eq", "value": "Ann"}])
