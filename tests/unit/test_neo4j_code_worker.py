# Copyright (c) 2026 Kenneth Stott
# Canary: 1c7e5a93-2d4b-4f86-9e30-b8a6f2c1d457
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Neo4j source read by Provisa's Rust worker (REQ-2491), against a scripted transaction API on
an ephemeral loopback port, in parity with the API caller (provisa/api_source/caller.py with the
``neo4j_tabular`` flattening) that read the source in Python: the same rows, value for value, and
the same failure told. Its statement is the compiled read, sent with its parameters and the mark a
read left before its answer terminates its transaction by (REQ-1905); its password is read from its
declared secret."""

# Requirements: REQ-2491, REQ-1905, REQ-2087

from __future__ import annotations

import asyncio
import base64
from datetime import date, datetime, timezone

import pytest

from provisa.api_source.caller import answer_rows, call_api
from provisa.api_source.models import ApiColumn, ApiColumnType
from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.core.auth_models import ApiAuthBasic
from provisa.neo4j import code_source as nc
from provisa.neo4j.source import Neo4jSourceConfig, build_endpoint
from provisa.neo4j.stop import MARK
from tests.neo4j_worker import DATABASE, SOURCE, Read, answered, neo4j_server

pytestmark = pytest.mark.unit

CYPHER = (
    "MATCH (p:Person) RETURN p.name AS name, p.age AS age, p.score AS score, "
    "p.active AS active, p.born AS born, p.seen AS seen, p.tags AS tags, p.info AS info, "
    "p.misc AS misc"
)
TYPED = [
    ("name", ApiColumnType.string),
    ("age", ApiColumnType.integer),
    ("score", ApiColumnType.number),
    ("active", ApiColumnType.boolean),
    ("born", ApiColumnType.date),
    ("seen", ApiColumnType.timestamp),
    ("tags", ApiColumnType.jsonb),
    ("info", ApiColumnType.jsonb),
    ("misc", ApiColumnType.string),
]
NAMES = [n for n, _ in TYPED]
#: Values as Neo4j's JSON gives them, each column holding values of more than one kind.
ROWS = [
    [
        "Ann",
        34,
        1.5,
        True,
        "1990-01-02",
        "2024-01-02T03:04:05.678Z",
        ["a", "b"],
        {"k": 1},
        [1, 2],
    ],
    [None, "41", 2, "false", "1985-12-31", "2024-06-01T12:00:00+02:00", [], {}, True],
    ["Bob", 7.9, "3.25", 1, None, "2024-01-02T03:04:05", "x", 5, {"a": "b"}],
    ["Cy"],
    ["Dee", 2**40, -0.0, "TRUE", "20240229", "2024-02-29", None, [None, 1.25], 2.5],
]


def _endpoint(query: str = CYPHER, typed=TYPED):
    cfg = Neo4jSourceConfig(source_id=SOURCE, host="127.0.0.1", port=0, database=DATABASE)
    return build_endpoint(cfg, "people", query, [ApiColumn(name=n, type=t) for n, t in typed])


def _tables(query: str = CYPHER, typed=TYPED) -> dict:
    table = nc.table_of(_endpoint(query, typed))
    assert table is not None
    return {"people": table}


@pytest.fixture
def read(tmp_path, monkeypatch):
    from provisa.core import secrets_store

    async def decrypted(admin_db, org_id, owner_id):
        return {"neo": "s3cret"} if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        return None

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    started: list[Read] = []

    def start(served, tables: dict | None = None, auth: dict | None = None) -> Read:
        directory = tmp_path / f"code{len(started)}"
        started.append(Read(directory, served, tables or _tables(), auth))
        return started[-1]

    yield start
    for one in started:
        one.stop()


def _python_rows(served, query: str = CYPHER, typed=TYPED) -> list[dict]:
    """The rows the API caller reads, a jsonb column's value the JSON value itself (as a code
    source's json field holds it)."""
    endpoint = _endpoint(query, typed)
    answer = asyncio.run(call_api(endpoint, {}, served.url))
    rows, cut = answer_rows(endpoint, answer, json_values=True)
    assert cut is None
    return rows


def _as_python(row: dict) -> dict:
    """A worker row as the API caller's: a timestamp is a UTC wall time with no zone."""
    return {
        k: v.astimezone(timezone.utc).replace(tzinfo=None) if isinstance(v, datetime) else v
        for k, v in row.items()
    }


def test_each_value_is_read_as_the_api_caller_reads_it(read):
    with neo4j_server() as served:
        served.answer = lambda sent: answered(NAMES, ROWS)
        worker_rows = read(served).all_rows("people")
        python_rows = _python_rows(served)
    assert [_as_python(r) for r in worker_rows] == python_rows
    assert worker_rows[0]["born"] == date(1990, 1, 2)
    assert worker_rows[0]["seen"] == datetime(2024, 1, 2, 3, 4, 5, 678000, tzinfo=timezone.utc)
    assert worker_rows[1]["seen"] == datetime(2024, 6, 1, 10, 0, tzinfo=timezone.utc)
    assert worker_rows[0]["misc"] == "[1, 2]" and worker_rows[1]["misc"] == "True"
    assert worker_rows[2]["misc"] == "{'a': 'b'}"
    assert worker_rows[1]["age"] == 41 and worker_rows[2]["age"] == 7
    assert worker_rows[3] == {"name": "Cy", **dict.fromkeys(NAMES[1:])}


def test_a_read_as_registered_is_the_cypher_as_registered(read):
    with neo4j_server() as served:
        served.answer = lambda sent: answered(NAMES, [])
        read(served).all_rows("people")
        [sent] = served.statements()
    path, headers, _ = served.requests[0]
    assert path == f"/db/{DATABASE}/tx/commit"
    assert headers["content-type"] == "application/json"
    assert "authorization" not in headers
    assert sent["statement"] == CYPHER
    assert set(sent["parameters"]) == {MARK}


def test_the_statement_sent_is_the_compiled_read_with_its_parameters(read):
    with neo4j_server() as served:
        served.answer = lambda sent: answered(["name", "age"], [["Ann", 34]])
        rows = read(served).all_rows(
            "people",
            columns=["name", "age"],
            filters=[
                {"column": "name", "op": "eq", "value": "Ann"},
                {"column": "age", "op": "gte", "value": 30},
            ],
            order_by=[{"column": "age", "descending": True, "nulls_first": True}],
            limit=5,
        )
        [sent] = served.statements()
    assert sent["statement"] == (
        f"CALL {{\n{CYPHER}\n}}\n"
        "WITH * WHERE (`name` = $p0 OR (`name` >= '') IS NULL) AND toInteger(`age`) >= $p1\n"
        "RETURN `name`, `age`\n"
        "ORDER BY toInteger(`age`) DESC\n"
        "LIMIT 5"
    )
    assert sent["parameters"]["p0"] == "Ann" and sent["parameters"]["p1"] == 30
    assert len(sent["parameters"][MARK]) == 32
    # A column the statement did not return is null.
    assert rows == [{**dict.fromkeys(NAMES), "name": "Ann", "age": 34}]


def test_a_count_of_rows_reads_every_row(read):
    with neo4j_server() as served:
        served.answer = lambda sent: answered(["$row"], [[True], [True]])
        rows = read(served).all_rows("people", columns=[])
        [sent] = served.statements()
    assert sent["statement"].endswith("RETURN true AS `$row`")
    assert len(rows) == 2


def test_the_password_is_read_from_its_declared_secret(read):
    auth = {"type": "basic", "username": "neo", "password": "${secret:neo}"}
    with neo4j_server() as served:
        served.answer = lambda sent: answered(NAMES, [])
        read(served, auth=auth).all_rows("people")
    sent = served.requests[0][1]["authorization"]
    assert sent == "Basic " + base64.b64encode(b"neo:s3cret").decode()


def test_a_username_given_as_a_reference_is_read_from_its_declared_secret(read, monkeypatch):
    monkeypatch.setenv("GRAPH_USER", "ada")
    auth = {"type": "basic", "username": "${env:GRAPH_USER}", "password": "${secret:neo}"}
    with neo4j_server() as served:
        served.answer = lambda sent: answered(NAMES, [])
        read(served, auth=auth).all_rows("people")
    sent = served.requests[0][1]["authorization"]
    assert sent == "Basic " + base64.b64encode(b"ada:s3cret").decode()


@pytest.mark.parametrize("login", [True, False], ids=["wrong", "none"])
def test_a_login_neo4j_does_not_take_is_told_as_the_api_caller_tells_it(read, login):
    """REQ-295: in words naming the source, never the address or a part of the login."""
    from provisa.neo4j.refusal import Neo4jLoginRefused

    auth = {"type": "basic", "username": "neo", "password": "${secret:neo}"} if login else None
    given = ApiAuthBasic(username="neo", password="s3cret") if login else None
    with neo4j_server() as served:
        served.answer = lambda sent: (401, {"errors": [{"code": "Neo.ClientError.Security"}]})
        with pytest.raises(w.CodeFailed) as failed:
            read(served, auth=auth).all_rows("people")
        with pytest.raises(Neo4jLoginRefused) as python_failed:
            asyncio.run(call_api(_endpoint(), {}, served.url, given))
    assert str(python_failed.value) in str(failed.value)
    for hidden in (served.url, "127.0.0.1", "s3cret"):
        assert hidden not in str(failed.value)


def test_a_failed_statement_is_told_as_the_api_caller_tells_it(read):
    errors = [
        {
            "code": "Neo.ClientError.Statement.SyntaxError",
            "message": "Invalid input 'RETRN'\n\"MATCH (p) RETRN p\"",
        },
        {"code": "Neo.DatabaseError.General.UnknownError", "message": "row holds 'secret'"},
    ]
    with neo4j_server() as served:
        served.answer = lambda sent: (200, {"results": [], "errors": errors})
        with pytest.raises(w.CodeFailed) as failed:
            read(served).all_rows("people")
        with pytest.raises(ValueError) as python_failed:
            _python_rows(served)
    told = str(python_failed.value)
    assert told == (
        "neo4j query failed: Neo.ClientError.Statement.SyntaxError: Invalid input 'RETRN'; "
        "Neo.DatabaseError.General.UnknownError"
    )
    assert told in str(failed.value)
    assert "secret" not in str(failed.value)


def test_a_cypher_returning_an_expression_unaliased_is_sent_as_registered(read):
    query = "MATCH (p:Person) RETURN p.name"
    tables = _tables(query, [("p.name", ApiColumnType.string)])
    with neo4j_server() as served:
        served.answer = lambda sent: answered(["p.name"], [["Ann"], ["Bob"]])
        rows = read(served, tables).all_rows(
            "people", filters=[{"column": "p.name", "op": "eq", "value": "Ann"}], limit=1
        )
        [sent] = served.statements()
    assert sent["statement"] == query
    # Nothing is pushed: the statement applies the filter and the limit to every row.
    assert [r["p.name"] for r in rows] == ["Ann", "Bob"]


def test_a_read_left_before_its_answer_terminates_its_transaction(read):
    from provisa.core import request_deadline

    with neo4j_server() as served:
        served.hold = True
        served.answer = lambda sent: answered(NAMES, [])
        started = read(served)
        with pytest.raises(TimeoutError):
            with request_deadline.within(1.0):  # the call is cancelled while it waits
                started.all_rows("people")
        assert served.terminated.wait(10)
        statements = served.statements()
    marked = statements[0]["parameters"][MARK]
    find, end = statements[1], statements[2]
    assert find["statement"].startswith("SHOW TRANSACTIONS")
    assert find["parameters"] == {"of": marked}
    assert end == {
        "statement": "TERMINATE TRANSACTIONS $ids",
        "parameters": {"ids": ["neo4j-transaction-1"]},
    }
