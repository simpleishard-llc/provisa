# Copyright (c) 2026 Kenneth Stott
# Canary: 16e4fd34-cb51-4cb5-9ea9-5cb1a3efd2af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2398: a JSON value compared with a jsonb constant answers as PostgreSQL's jsonb does on an
engine with no jsonb: key order, spacing, a repeated key and a number's spelling are no difference,
and any other difference is one. Each document is compared with every other on DuckDB and on
ClickHouse (chdb); tests/integration/test_jsonb_equality_on_engines.py holds PostgreSQL itself,
Trino and a ClickHouse server to the same groups."""

# Requirements: REQ-2398, REQ-2236

from __future__ import annotations

import json

import duckdb
import pytest

from provisa.core.pg_error import PostgresError
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import transpile

#: Documents PostgreSQL's jsonb holds equal, a group a line; two of different groups are not equal.
GROUPS: list[list[str]] = [
    ['{"a":2}', '{"a": 2}', ' { "a" : 2.0 } ', '{"a":2e0}', '{"a":20E-1}', '{"a":1,"a":2}'],
    ['{"a":2,"a":1}', '{"a":1}'],
    ['{"a":"2"}'],
    ['{"a":2,"b":null}', '{"b":null, "a":2}'],
    ['{"a":null}'],
    ['{"b":null}'],
    ["{}", " { } "],
    ["[]", "[ ]"],
    ["null", " null "],
    ["true", " true"],
    ["false"],
    ['"true"'],
    ['"null"'],
    ["0", "-0", "0.0", "0e5", "-0.00"],
    ["5", "5.0", "0.5e+1"],
    ["-5", "-5.00"],
    ['"5"'],
    ['"n5"'],
    ["100", "1.0E2", "1e2"],
    ["[1,2]", "[1, 2]", "[1.0, 2e0]"],
    ["[2,1]"],
    ["[1,2,2]"],
    ["[null]"],
    ['[""]'],
    ['""'],
    ['" "'],
    ['{"a":[]}'],
    ['{"a":{}}'],
    ['{"sa":2}'],
    ['{"":1}'],
    ['{"a":{"b":1},"a":{"c":2}}', '{"a":{"c":2}}'],
    ['[[1,2],[3,{"x":[{"y":1.50}]}]]', '[[1,2],[3,{"x":[{"y":1.5}]}]]'],
    ['[[1,2],[3,{"x":[{"y":1.51}]}]]'],
    ["12345678901234567890123"],
    ["12345678901234567890124"],
    ["1e22", "10000000000000000000000"],
    ['"日本語😀"', '"\\u65e5\\u672c\\u8a9e\\ud83d\\ude00"'],
    [
        '{"k\\"q\'.$[0]":"a\\\\b\\n\\u0041 1.50 {,"}',
        '{ "k\\"q\'.$[0]" : "a\\\\b\\nA 1.50 {," }',
    ],
    ['{"k\\"q\'.$[0]":"a\\\\b\\nA 1.5 {,"}'],
]
#: Decimals a double holds as one: equal on no engine that keeps a number's digits (Trino's JSON
#: type reads each as a double).
LONG_DECIMALS = [["0.1234567890123456789012"], ["0.1234567890123456789013"]]


def compared(document: str, op: str = "=") -> str:
    """The statement that compares ``docs.doc`` with ``document``, as PostgreSQL reads it."""
    return f"SELECT i FROM docs WHERE doc {op} '" + document.replace("'", "''") + "'::jsonb"


def numbered(groups: list[list[str]]) -> list[tuple[int, int, str]]:
    """Each document with its number and its group's."""
    flat = [(group, text) for group, texts in enumerate(groups) for text in texts]
    return [(i, group, text) for i, (group, text) in enumerate(flat)]


_DOCS = numbered(GROUPS + LONG_DECIMALS)
_NULL = -1  # a NULL document: neither equal nor unequal


@pytest.fixture(scope="module")
def duck():
    con = duckdb.connect()
    con.execute("CREATE TABLE docs (i INTEGER, doc JSON)")
    con.executemany(
        "INSERT INTO docs VALUES (?, ?)", [(i, text) for i, _, text in _DOCS] + [(_NULL, None)]
    )
    return lambda sql: sorted(
        r[0] for r in con.execute(transpile(sql, "duckdb", generated=True)).fetchall()
    )


@pytest.fixture(scope="module")
def house():
    from chdb import session

    server = session.Session()
    server.query("CREATE TABLE docs (i Int32, doc Nullable(String)) ENGINE = Memory")
    rows = [{"i": i, "doc": text} for i, _, text in _DOCS] + [{"i": _NULL, "doc": None}]
    server.query("INSERT INTO docs FORMAT JSONEachRow " + "\n".join(map(json.dumps, rows)))

    def run(sql: str) -> list[int]:
        data = server.query(
            transpile(sql, "clickhouse", generated=True), "JSONCompactEachRow"
        ).data()
        return sorted(json.loads(line)[0] for line in data.splitlines() if line)

    yield run
    server.close()


@pytest.mark.parametrize("engine", ["duck", "house"])
@pytest.mark.parametrize(("group", "document"), [(g, text) for _, g, text in _DOCS])
def test_a_document_equals_its_group_alone(request, engine, group, document):
    run = request.getfixturevalue(engine)
    assert run(compared(document)) == [i for i, g, _ in _DOCS if g == group]
    assert run(compared(document, "<>")) == [i for i, g, _ in _DOCS if g != group]


def test_a_constant_on_the_left_is_the_same_comparison(duck):
    assert duck("SELECT i FROM docs WHERE '{\"a\": 2}'::jsonb = doc") == duck(compared('{"a":2}'))


def test_a_deep_constant_is_planned_in_time(duck):
    """DuckDB binds a lambda's body twice: nested, 40 levels of them would never be planned."""
    deep = "[" * 40 + "1" + "]" * 40
    assert duck(compared(deep)) == []


@pytest.mark.parametrize("engine", ["snowflake", "bigquery", "databricks", "tsql", "mysql"])
@pytest.mark.parametrize(("op", "name"), [("=", "jsonb_eq"), ("<>", "jsonb_ne")])
def test_an_engine_with_no_form_refuses_the_comparison_by_name(engine, op, name):
    with pytest.raises(FunctionRefused, match=rf"{name}\(\) has no form on {engine}"):
        transpile(compared('{"a":2}', op), engine, generated=True)


@pytest.mark.parametrize(
    ("document", "sqlstate"), [("{a:1}", "22P02"), ("NaN", "22P02"), ("1e131072", "22003")]
)
def test_a_constant_postgresql_refuses_is_refused(document, sqlstate):
    with pytest.raises(PostgresError) as refused:
        transpile(compared(document), "duckdb", generated=True)
    assert refused.value.sqlstate == sqlstate
