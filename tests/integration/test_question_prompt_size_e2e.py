# Copyright (c) 2026 Kenneth Stott
# Canary: c7b00723-0c85-4f5d-a4e6-530ff09bfe21
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a question of the API choice sends the model on the weblogs demo (REQ-603, REQ-2465).

The question's tables are selected before the query is generated, so the schema the generation
reads is of those tables. It was the role's whole schema, Provisa's own tables among them: about
209,000 tokens for one question of a demo of eight tables, which the model provider refused.

The model is a stand-in on the loopback, so no vendor is asked and nothing is spent: it names the
table the question needs, then answers with a query over the schema it was sent. The server, the
demo's database and the answer are real."""

# Requirements: REQ-603, REQ-2465

from __future__ import annotations

import json
import re
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
import yaml
from graphql import build_schema, print_type

from provisa.nl.paths import root_list_types
from tests.integration.test_weblogs_demo import _DEMO, WeblogsStack

pytestmark = [pytest.mark.integration]

#: The variable the stand-in's endpoint names for its key.
_KEY = "QUESTION_PROMPT_MODEL_KEY"
_HEADERS = {"X-Provisa-Role": "org_admin"}
_SDL = re.compile(r"\nSCHEMA CONTEXT \(GraphQL SDL, role-scoped\):\n(.*)\nQUESTION:\n", re.S)
#: The customers' count over the whole table, as the sent schema spells its root field.
_COUNT_FIELD = re.compile(r"^  ((?:\w+__)?customers_?aggregate)\b", re.M | re.I)
#: The most characters the generation's prompt holds for a question of one table: a tenth of what
#: the provider allowed when it refused the whole schema. It counted 120,360 tokens in the 460,000
#: characters and allowed 60,215, about 230,000 characters.
_MOST_CHARS = 23_000


class _Model:
    """An OpenAI-compatible endpoint: the table selector's and the query generator's model."""

    def __init__(self) -> None:
        self.schemas: list[str] = []
        self.prompts: list[str] = []
        model = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the base class's name for it
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                body = json.dumps(
                    {
                        "id": "chatcmpl-1",
                        "object": "chat.completion",
                        "created": 0,
                        "model": asked["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": model.answer(asked["messages"][-1]["content"]),
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                """Nothing: the test reads what was sent."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def answer(self, prompt: str) -> str:
        if prompt.startswith("Tables: "):
            return "customers"
        sent = _SDL.search(prompt)
        assert sent is not None, prompt[:2000]
        self.prompts.append(prompt)
        self.schemas.append(sent.group(1))
        field = _COUNT_FIELD.search(sent.group(1))
        assert field is not None, "the schema sent has no count of customers"
        return f"query CustomerCount {{ {field.group(1)} {{ aggregate {{ count }} }} }}"

    def close(self) -> None:
        self._server.shutdown()


@pytest.fixture(scope="module")
def model():
    serving = _Model()
    try:
        yield serving
    finally:
        serving.close()


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    demo = WeblogsStack(tmp_path_factory.mktemp("weblogs"))
    try:
        demo.up()
        yield demo
    finally:
        demo.down()


@pytest.fixture(scope="module")
def server(stack, model, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    config: dict[str, Any] = yaml.safe_load((_DEMO / "config.yaml").read_text())
    config["ai_endpoints"] = [
        {"id": "stand-in", "style": "openai", "base_url": model.url, "api_key_env": _KEY}
    ]
    asked = {"vendor": "stand-in", "model": "stand-in-model"}
    config["ai_models"] = {"table_selection": asked, "sql_generation": asked}
    path = tmp_path_factory.mktemp("prompt") / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = IsolatedServer(
        "question_prompt",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        env={
            **stack.env,
            _KEY: "the-stand-in-reads-no-key",
            "PROVISA_LOGS_ALLOWED_ROOTS": str(stack.home / "logs"),
            "PROVISA_DATA_DIR": str(stack.home / "provisa"),
        },
    )
    srv.start(timeout=300)
    try:
        yield srv
    except BaseException:
        print(srv.dump_stderr_debug()[-6000:])
        raise
    finally:
        srv.stop_process()


def _ask(server: Any, question: str) -> dict[str, dict[str, Any]]:
    """Each language's branch of a question of the API choice."""
    asked = httpx.post(
        f"{server.base_url}/query/nl",
        json={"q": question, "strict": "api"},
        headers=_HEADERS,
        timeout=60,
    )
    assert asked.status_code in (200, 202), asked.text
    url = f"{server.base_url}/query/nl/{asked.json()['job_id']}/stream"
    branches = {}
    with httpx.stream("GET", url, headers=_HEADERS, timeout=300) as resp:
        assert resp.status_code == 200, resp.read()
        for line in resp.iter_lines():
            if line.startswith("data:"):
                event = json.loads(line[5:].strip())
                if "target" in event:
                    branches[event["target"]] = event
    return branches


def _makeup(sdl: str) -> str:
    """``sdl``'s size and what it is of: the characters of each listed table's types, and of the
    root types and the shared ones, for a failure to say what the prompt holds."""
    schema = build_schema(sdl)
    tables = sorted(set(root_list_types(schema).values()), key=len, reverse=True)
    sizes: Counter[str] = Counter()
    for name, held in schema.type_map.items():
        if not name.startswith("__"):
            sizes[next((t for t in tables if name.startswith(t)), name)] += len(print_type(held))
    return f"{len(sdl)} characters, {len(tables)} tables listed: {sizes.most_common(150)}"


def test_a_question_of_one_table_sends_the_model_that_table_alone(server, model):
    sql = _ask(server, "How many customers does the shop have?")["sql"]

    assert sql["error"] is None, sql
    assert "200" in json.dumps(sql["result"]["rows"]), sql
    assert len(model.schemas) == 1, "one generation answers it"
    makeup = _makeup(model.schemas[0])
    listed = sorted(set(root_list_types(build_schema(model.schemas[0])).values()))
    assert [re.sub(r"^.*_", "", t).lower() for t in listed] == ["customers"], makeup
    assert len(model.prompts[0]) < _MOST_CHARS, makeup
    assert sql["how"]["model_input"]["tables_described"] == 1
