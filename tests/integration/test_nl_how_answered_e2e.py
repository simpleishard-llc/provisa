# Copyright (c) 2026 Kenneth Stott
# Canary: 096608e1-4c65-4a05-88da-49b32410ef0b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: how an Ask your data answer was reached (REQ-2427 (5)), over the job's stream.

The ``test`` instance: an isolated server on DuckDB with its own control plane, its models pointed
at an OpenAI-compatible endpoint this test serves, so everything after the model's reply is the
product's own: the governed run, its plan and its record. A question joining two tables, one under a row
rule that reads a third the role is not served, is asked strict and not, by a reader and by a role
that administers rules."""

# Requirements: REQ-2427

from __future__ import annotations

import json
import os
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_CLERK = "clerk"
_STEWARD = "rule_steward"
_BOTH = [_CLERK, _STEWARD]
_RULE = "id IN (SELECT person_id FROM public.badges WHERE active)"
_MODEL = "stand-in"
# The vendor client is not built without a key; this test's endpoint reads none.
_KEY_VARIABLE = "NL_TEST_ENDPOINT_KEY"

_SQL = (
    "SELECT people.name, COUNT(parcels.id) AS parcel_count FROM sales.parcels "
    "JOIN sales.people ON parcels.person_id = people.id GROUP BY people.name LIMIT 100"
)
_GRAPHQL = "{ s__parcels { id owner { name } } }"


# REQ-2427, THE COLUMNS OF AN ANSWER: a question that names no columns, answered with every column
# the role is served, or with only some of them.
_PEOPLE = "list the people"
_SOME_PEOPLE = "list the people, briefly"
_MASK = "HIDDEN"
_SENT: list[str] = []


def _people(said: str) -> str:
    some = _SOME_PEOPLE in said
    if "You are a table selector" in said:
        return "people"
    if "You are a SQL generator" in said:
        return f"SELECT id, name{'' if some else ', email'} FROM sales.people LIMIT 100"
    if "GraphQL query" in said:
        return f"{{ s__people {{ id name{'' if some else ' email'} }} }}"
    return "MATCH (p:Sales:People) RETURN p.id AS id"


def _reply(body: dict) -> str:
    said = "\n".join(str(m["content"]) for m in body["messages"])
    if _PEOPLE in said:
        _SENT.append(said)
        return _people(said)
    if "You are a table selector" in said:
        return "parcels, people"
    if "You are a SQL generator" in said:
        return _SQL
    if "GraphQL query" in said:
        return _GRAPHQL
    return "MATCH (a:Parcels)-[:IS_OWNER]->(b:People) RETURN b.name AS name"


@pytest.fixture(scope="module")
def model():
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answer = json.dumps(
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": _reply(body)},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, format, *args) -> None:  # noqa: A002 -- the base method's name
            pass

    served = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=served.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{served.server_address[1]}/v1"
    served.shutdown()


def _table(name: str, columns: dict[str, str], visible_to: list[str]) -> dict[str, Any]:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "visible_to": visible_to,
                "is_primary_key": column == "id",
            }
            for column, kind in columns.items()
        ],
    }


def _people_table() -> dict[str, Any]:
    """People, whose email both roles read masked and whose ssn neither is served."""
    table = _table("people", {"id": "integer", "name": "varchar", "email": "varchar"}, _BOTH)
    table["columns"][-1]["masks"] = [
        {"to": ["org_admin"], "mask": None},
        {"mask": {"type": "constant", "value": _MASK}},
    ]
    table["columns"] += _table("people", {"ssn": "varchar"}, ["org_admin"])["columns"]
    return table


@pytest.fixture(scope="module")
def server(model):
    vendor = {"vendor": "test-endpoint", "model": _MODEL}
    boot = WorkerBoot(
        1,
        pg_host=os.environ.get("PG_HOST", "localhost"),
        pg_port=int(os.environ.get("PG_PORT", "5432")),
        extra_config={
            "ai_endpoints": [
                {
                    "id": "test-endpoint",
                    "style": "openai",
                    "base_url": model,
                    "api_key_env": _KEY_VARIABLE,
                }
            ],
            "ai_models": {"sql_generation": vendor, "table_selection": vendor},
            "tables": [
                _people_table(),
                _table("parcels", {"id": "integer", "person_id": "integer"}, _BOTH),
                _table("badges", {"person_id": "integer", "active": "boolean"}, ["org_admin"]),
            ],
            "relationships": [
                {
                    "id": "parcels-owner",
                    "source_table_id": "parcels",
                    "source_column": "person_id",
                    "target_table_id": "people",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                    "graphql_alias": "owner",
                }
            ],
            "roles": [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results", *more],
                    "domain_access": ["sales"],
                    # REQ-603: may ask non-strict, so both generations are asked for.
                    "relationship_guard": False,
                }
                for role, more in ((_CLERK, []), (_STEWARD, ["access_config"]))
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "people",
                    "role_id": role,
                    "filter": _RULE,
                }
                for role in _BOTH
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false", _KEY_VARIABLE: "unread"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for statement in (
                "CREATE TABLE public.people (id integer PRIMARY KEY, name text, email text, ssn text)",
                "CREATE TABLE public.parcels (id integer PRIMARY KEY, person_id integer)",
                "CREATE TABLE public.badges (person_id integer, active boolean)",
                "INSERT INTO public.people VALUES (1, 'ann', 'ann@x.test', '111'), "
                "(2, 'bo', 'bo@x.test', '222')",
                "INSERT INTO public.parcels VALUES (10, 1), (11, 1), (12, 2)",
                "INSERT INTO public.badges VALUES (1, true), (2, false)",
            ):
                conn.execute(sa.text(statement))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _ask(boot, role: str, *, strict: bool, question: str = "parcels per person") -> dict[str, dict]:
    """The branches the job's stream carries, by language, asked as the page asks: the role, or
    several, in the header alone."""
    base = f"http://127.0.0.1:{boot.ports['http']}/query/nl"
    headers = {"Content-Type": "application/json", "x-provisa-role": role}
    asked = urllib.request.Request(
        base,
        data=json.dumps({"q": question, "strict": strict}).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(asked, timeout=60) as resp:
        job_id = json.loads(resp.read())["job_id"]
    stream = urllib.request.Request(f"{base}/{job_id}/stream", headers=headers)
    with urllib.request.urlopen(stream, timeout=180) as resp:
        events = resp.read().decode().split("\n\n")
    branches = [
        json.loads(e.split("data: ", 1)[1]) for e in events if e.startswith("event: branch")
    ]
    return {b["target"]: b for b in branches}


@pytest.mark.parametrize("role", _BOTH)
@pytest.mark.parametrize("strict", [True, False], ids=["strict", "best_effort"])
def test_the_answer_says_how_it_was_reached(server, role, strict):
    branches = _ask(server, role, strict=strict)
    sql = branches["sql"]
    assert sql["error"] is None, sql
    assert "bo" not in json.dumps(sql["result"]), "the row rule was not applied"

    how = sql["how"]
    assert sorted(how["tables"]) == ["parcels", "people"]
    (join,) = how["joins"]
    assert sorted((s["table"], s["column"]) for s in join.values()) == [
        ("parcels", "person_id"),
        ("people", "id"),
    ]
    sent = how["model_input"]
    assert (sent["tables_named"], sent["attempts"], sent["run_errors"]) == (2, 1, 0)
    assert sent["tables_described"] >= 2

    # The rule is said to every reader; its text, and the table only it reads, to who administers
    # rules alone.
    security = how["row_security"]
    assert (security["roles"], security["applied"]) == ([role], True)
    (limited,) = security["tables"]
    assert limited["table"] == "people"
    if role == _STEWARD:
        assert "badges" in limited["rule"]
    else:
        assert limited["rule"] is None
        # Nor does the statement shown beside it name the rule or the table it reads.
        assert "badges" not in json.dumps(sql) and "active" not in json.dumps(sql)


def test_several_roles_asked_as_one_are_each_named(server):
    """The page's "Role: All": the header names every role held and the job runs as them all."""
    sql = _ask(server, ",".join(_BOTH), strict=True)["sql"]
    assert sql["error"] is None, sql
    assert "bo" not in json.dumps(sql["result"]), "the row rule was not applied"
    security = sql["how"]["row_security"]
    assert (sorted(security["roles"]), security["applied"]) == (sorted(_BOTH), True)
    (limited,) = security["tables"]
    assert limited["table"] == "people" and "badges" in limited["rule"]


def test_best_effort_cypher_has_its_own_account(server):
    cypher = _ask(server, _CLERK, strict=False)["cypher"]
    assert cypher["error"] is None, cypher
    assert sorted(cypher["how"]["tables"]) == ["parcels", "people"]
    assert len(cypher["how"]["joins"]) == 1
    assert cypher["how"]["row_security"]["applied"] is True


@pytest.mark.parametrize("strict", [True, False], ids=["strict", "best_effort"])
def test_every_served_column_is_answered_masked_where_the_role_reads_it_masked(server, strict):
    _SENT.clear()
    sql = _ask(server, _CLERK, strict=strict, question=_PEOPLE)["sql"]
    assert sql["error"] is None, sql
    assert sql["result"]["columns"] == ["id", "name", "email"]
    (row,) = sql["result"]["rows"]
    assert (row["name"], row["email"]) == ("ann", _MASK)
    assert sql["how"]["left_out"] == []
    # What the role is not served is neither sent to the model nor said.
    assert _SENT and "ssn" not in "\n".join(_SENT) and "ssn" not in json.dumps(sql)


@pytest.mark.parametrize("strict", [True, False], ids=["strict", "best_effort"])
def test_the_answer_lists_the_served_columns_it_leaves_out(server, strict):
    sql = _ask(server, _CLERK, strict=strict, question=_SOME_PEOPLE)["sql"]
    assert sql["error"] is None, sql
    assert sql["how"]["left_out"] == [{"table": "people", "columns": ["email"]}]


def test_a_grouping_lists_none(server):
    assert _ask(server, _CLERK, strict=False)["sql"]["how"]["left_out"] == []
