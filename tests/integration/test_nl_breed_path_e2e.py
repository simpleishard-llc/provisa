# Copyright (c) 2026 SimpleIsHard LLC
# Canary: cdb0883e-48cb-4685-abe2-e57e49eab176
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-603): the default demo answers "What is the adoption rate for each breed linked to
inquiries?" in the pet-store and shelter domains, strict and not.

The ``test`` instance: an isolated start of config/provisa-install.yaml on DuckDB with its demo
sources, its models pointed at an OpenAI-compatible endpoint this test serves. The table selector
names both breed tables, animal_breed (one breed by its required name argument, related to
nothing) and animal_breeds, beside pets and inquiries, as the report's selection did; the answer
was Not available, "no registered relationship connects shelter.animal_breed to the other tables
the question names". The stand-in writes the query that walks inquiries -> pets -> animal_breeds
only when the prompt gives that path, so a panel with a query is one the path reached."""

from __future__ import annotations

import json
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import REPO, Instance

pytestmark = [pytest.mark.integration, pytest.mark.isolated]

_QUESTION = "What is the adoption rate for each breed linked to inquiries?"
_ROLE = "org_admin"
_DOMAINS = ["pet-store", "shelter"]
_MODEL = "stand-in"
_KEY_VARIABLE = "NL_BREED_ENDPOINT_KEY"

_GRAPHQL = "{ ps__pets { available animalBreed { name } inquiries { id status } } }"
_TWO_ROOTS = "{ ps__pets { name } ps__inquiries { id } }"
_SQL = (
    "SELECT animal_breeds.name AS breed, COUNT(inquiries.id) AS inquiry_count "
    "FROM pet_store.inquiries JOIN pet_store.pets ON inquiries.pet_id = pets.id "
    "JOIN shelter.animal_breeds ON pets.breed_name = animal_breeds.name "
    "GROUP BY animal_breeds.name"
)
_CYPHER = (
    "MATCH (inquiries:PetStore:Inquiries)-[:HAS_PETS]-(pets:PetStore:Pets), "
    "(pets)-[:BREED_INFO]-(animal_breeds:Shelter:AnimalBreeds) "
    "RETURN animal_breeds.name AS breed, count(inquiries) AS inquiry_count"
)
#: What each language's first prompt says of the path (provisa/nl/paths.py).
_GRAPHQL_PATH = "Root the query at ps__pets"
_SQL_PATH = "JOIN shelter.animal_breeds ON pets.breed_name = animal_breeds.name"
_CYPHER_PATH = "-[:BREED_INFO]-(animal_breeds:Shelter:AnimalBreeds)"


def _reply(body: dict) -> str:
    said = "\n".join(str(m["content"]) for m in body["messages"])
    if "You are a table selector" in said:
        return "animal_breed, animal_breeds, pets, inquiries"
    if "You are a SQL generator" in said:
        return _SQL if _SQL_PATH in said else "SELECT name FROM shelter.animal_breed"
    if "Generate a read-only Cypher query" in said:
        return _CYPHER if _CYPHER_PATH in said else "MATCH (b:Shelter:AnimalBreed) RETURN b"
    if "Generate a GraphQL query" in said:
        return _GRAPHQL if _GRAPHQL_PATH in said else _TWO_ROOTS
    return "NOT_APPLICABLE"


@pytest.fixture(scope="module")
def model() -> Iterator[str]:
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


@pytest.fixture(scope="module")
def instance(model, tmp_path_factory) -> Iterator[Instance]:
    from _pytest.monkeypatch import MonkeyPatch

    path = tmp_path_factory.mktemp("nl_breed_path") / "config.yaml"
    config = yaml.safe_load((REPO / "config" / "provisa-install.yaml").read_text())
    vendor = {"vendor": "test-endpoint", "model": _MODEL}
    config["ai_endpoints"] = [
        {"id": "test-endpoint", "style": "openai", "base_url": model, "api_key_env": _KEY_VARIABLE}
    ]
    config["ai_models"] = {"sql_generation": vendor, "table_selection": vendor}
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    mp = MonkeyPatch()
    mp.setattr(smoke, "CONFIG", str(path))
    mp.setenv(_KEY_VARIABLE, "unread")
    try:
        yield from smoke.instance.__wrapped__()
    finally:
        mp.undo()


def _ask(inst: Instance, *, strict: bool) -> dict[str, dict]:
    """The branches the job's stream carries, by language, asked as the page asks."""
    base = f"{inst.url}/query/nl"
    headers = {"Content-Type": "application/json", "x-provisa-role": _ROLE}
    asked = urllib.request.Request(
        base,
        data=json.dumps({"q": _QUESTION, "strict": strict, "domains": _DOMAINS}).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(asked, timeout=60) as resp:
        job_id = json.loads(resp.read())["job_id"]
    stream = urllib.request.Request(f"{base}/{job_id}/stream", headers=headers)
    with urllib.request.urlopen(stream, timeout=300) as resp:
        events = resp.read().decode().split("\n\n")
    branches = [
        json.loads(e.split("data: ", 1)[1]) for e in events if e.startswith("event: branch")
    ]
    return {b["target"]: b for b in branches}


@pytest.mark.parametrize("strict", [True, False], ids=["strict", "best_effort"])
def test_the_breed_question_is_answered_along_its_path(instance, strict):
    branches = _ask(instance, strict=strict)
    log = instance.backend_log()[-6000:]
    for target in ("graphql", "sql", "cypher"):
        branch = branches[target]
        assert "no registered relationship connects" not in (branch["error"] or ""), (
            target,
            branch,
            log,
        )
    graphql, sql = branches["graphql"], branches["sql"]
    assert graphql["error"] is None, (graphql, log)
    assert graphql["query"].replace(" ", "") == _GRAPHQL.replace(" ", "")
    assert sql["error"] is None, (sql, log)
    assert sql["result"], (sql, log)
    assert {"animal_breeds", "inquiries", "pets"} <= set(sql["how"]["tables"]), sql["how"]
