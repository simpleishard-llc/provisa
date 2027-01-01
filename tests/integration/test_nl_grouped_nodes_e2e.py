# Copyright (c) 2026 Kenneth Stott
# Canary: 3f7a9c20-1e64-4d8b-b5a3-0c92e6f71d58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: an Ask your data question of the API choice whose GraphQL groups and selects a relationship under the
groups' nodes -- the default demo's suggested 'How many customer inquiries are there by
species?', answered as ``inquiries_group_by(by: [pet_id]) { ... nodes { pet { species } } }``.

The ``test`` instance: an isolated server on its own control plane, its models pointed at an
OpenAI-compatible endpoint this test serves, which writes that shape on every attempt. Its
compiled statement aggregates each group's rows as ``COALESCE(JSON_AGG(...), '[]')``; the loop's
check refused it as a raw column, so every attempt failed and the question answered Not
available on SQL, GraphQL and Cypher. It is answered on the first attempt, its rows carrying
every inquiry's species: three inquiries about dogs (two dogs), one about a cat."""

# Requirements: REQ-355, REQ-464, REQ-603, REQ-654

from __future__ import annotations

import json
import os
import re
import threading
import urllib.request
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_ROLE = "front_desk"
_MODEL = "stand-in"
# The vendor client is not built without a key; this test's endpoint reads none.
_KEY_VARIABLE = "NL_TEST_ENDPOINT_KEY"
_QUESTION = "How many customer inquiries are there by species?"
_SQL = (
    "SELECT pets.species, COUNT(inquiries.id) AS inquiry_count FROM sales.inquiries "
    "JOIN sales.pets ON inquiries.pet_id = pets.id GROUP BY pets.species"
)


def _graphql(said: str) -> str:
    """The shape the screenshot's model wrote, in the names the SDL it was sent gives: the
    inquiries group-by root, grouped by its pet key, each group's rows with their pet's species."""
    # The SDL's field, by its typed by: argument -- the prompt's own example names the root too.
    # Spelled by the served convention: the harness's apollo_graphql serves inquiriesGroupBy.
    root = re.search(r"\b(\w*inquiries(?:_group_by|GroupBy))\(\s*by:\s*\[(\w+)!\]!", said)
    assert root is not None, "the SDL sent names no inquiries group-by root"
    values = re.search(r"enum " + root.group(2) + r"\s*\{([^}]*)\}", said)
    assert values is not None, root.group(2)
    (pet_key,) = [
        v for v in re.findall(r"\b\w+\b", values.group(1)) if v.lower() in ("pet_id", "petid")
    ]
    return (
        "query InquiriesBySpecies {\n"
        f"  {root.group(1)}(by: [{pet_key}]) {{\n"
        "    groupKey\n"
        "    aggregate { count }\n"
        "    nodes { pet { species } }\n"
        "  }\n"
        "}"
    )


def _reply(body: dict) -> str:
    said = "\n".join(str(m["content"]) for m in body["messages"])
    if "You are a table selector" in said:
        return "inquiries, pets"
    if "You are a SQL generator" in said:
        return _SQL
    if "GraphQL query" in said:
        return _graphql(said)
    return "MATCH (i:Inquiries)-[:PET]->(p:Pets) RETURN p.species AS species, count(i) AS n"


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


def _table(name: str, columns: dict[str, str]) -> dict[str, Any]:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "enable_group_by": True,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "visible_to": [_ROLE],
                "is_primary_key": column == "id",
            }
            for column, kind in columns.items()
        ],
    }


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
                _table("pets", {"id": "integer", "name": "varchar", "species": "varchar"}),
                _table("inquiries", {"id": "integer", "pet_id": "integer"}),
            ],
            "relationships": [
                {
                    "id": "inquiries-pet",
                    "source_table_id": "inquiries",
                    "source_column": "pet_id",
                    "target_table_id": "pets",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                    "graphql_alias": "pet",
                }
            ],
            "roles": [
                {
                    "id": _ROLE,
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["sales"],
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false", _KEY_VARIABLE: "unread"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for statement in (
                "CREATE TABLE public.pets (id integer PRIMARY KEY, name text, species text)",
                "CREATE TABLE public.inquiries (id integer PRIMARY KEY, pet_id integer)",
                "INSERT INTO public.pets VALUES (1, 'rex', 'dog'), (2, 'fido', 'dog'), "
                "(3, 'tom', 'cat')",
                "INSERT INTO public.inquiries VALUES (10, 1), (11, 1), (12, 2), (13, 3)",
            ):
                conn.execute(sa.text(statement))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _ask(boot) -> dict[str, dict]:
    """The branches the job's stream carries, by language, asked by the API choice as the page asks."""
    base = f"http://127.0.0.1:{boot.ports['http']}/query/nl"
    headers = {"Content-Type": "application/json", "x-provisa-role": _ROLE}
    asked = urllib.request.Request(
        base,
        data=json.dumps({"q": _QUESTION, "strict": "api"}).encode(),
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


def _species(value: Any, seen: Counter) -> Counter:
    """Each node's pet species in ``value`` -- a branch's answer, its nodes a list or JSON text --
    counted once per node."""
    if isinstance(value, str) and value[:1] in "[{":
        return _species(json.loads(value), seen)
    if isinstance(value, dict):
        pet = value.get("pet")
        if isinstance(pet, dict) and "species" in pet:
            seen[pet["species"]] += 1
        for inner in value.values():
            _species(inner, seen)
    elif isinstance(value, list):
        for inner in value:
            _species(inner, seen)
    return seen


@pytest.fixture(scope="module")
def branches(server) -> dict[str, dict]:
    return _ask(server)


@pytest.mark.parametrize("target", ["graphql", "sql"])
def test_the_question_is_answered_with_every_inquiry_s_species(branches, target):
    branch = branches[target]
    assert branch["error"] is None, branch
    assert "nodes" in branch["query"] and "pet" in branch["query"]
    assert _species(branch["result"], Counter()) == Counter({"dog": 3, "cat": 1}), branch["result"]


def test_it_was_answered_on_the_first_attempt(branches):
    sent = branches["sql"]["how"]["model_input"]
    assert (sent["attempts"], sent["run_errors"]) == (1, 0), sent
