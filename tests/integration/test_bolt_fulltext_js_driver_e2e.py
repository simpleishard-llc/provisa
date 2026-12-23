# Copyright (c) 2026 Kenneth Stott
# Canary: 5e2b9c71-48d3-4f6a-a1c0-9d37e8b2f416
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2167 (a), amended 2026-12-22 (Bloom and Linkurious): the Neo4j JavaScript driver -- the
driver under Bloom, Browser and Linkurious -- finds a full-text index over Bolt and searches
through it, on a real server.

One isolated server (DuckDB engine, a SQLite source, a control plane of its own, a stand-in
embedding model on loopback) registers an articles table whose body column is tagged
``natural_language``, and waits until the column is embedded. The driver lists the full-text
indexes (``SHOW FULLTEXT INDEXES``), finds the articles' index on its label and property, calls
``db.index.fulltext.queryNodes`` with a Lucene query and ``{limit: 2}``, and reads back nodes and
float scores, best first; an unknown index fails with Neo4j's ProcedureCallFailed.

Lands on the TEST instance only: one isolated server over a database the harness creates."""

# Requirements: REQ-2167, REQ-2282

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import subprocess
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration]

_ORG = "bolt_fulltext_js"
_ADMIN = "org_admin"
#: The driver version run: the 5.x line Bloom and Browser ship with.
_DRIVER = "neo4j-driver@5.28.1"
_ARTICLES = [
    (1, "Graphs", "A knowledge graph links entities by their relationships."),
    (2, "Tables", "A relational table holds rows of one shape."),
    (3, "Search", "Full text search ranks the graph documents by their words."),
    (4, "Cooking", "Boil the pasta for nine minutes."),
]

_SCRIPT = r"""
const neo4j = require("neo4j-driver");
const [url, role] = process.argv.slice(2);
(async () => {
  const driver = neo4j.driver(url, neo4j.auth.basic(role, ""));
  const session = driver.session();
  const out = {};
  try {
    const listed = await session.run(
      "SHOW FULLTEXT INDEXES YIELD name, type, entityType, labelsOrTypes, properties"
    );
    out.indexes = listed.records.map((r) => r.toObject());
    const index = out.indexes.find((i) => i.labelsOrTypes.includes("Articles"));
    out.index = index ? index.name : null;
    if (!index) {
      // What the text search says of the tagged column, for the failure's message.
      const searched = await session.run("CALL provisa.search_text('graph', 5, '', '')");
      console.error(JSON.stringify({ indexes: out.indexes, search: searched.records.map((r) => r.toObject()) }));
      process.exit(2);
    }
    const result = session.run(
      "CALL db.index.fulltext.queryNodes($index, $query, {limit: 2}) YIELD node, score " +
        "RETURN node, score",
      { index: out.index, query: "graph AND NOT pasta" }
    );
    // The columns the server's SUCCESS to RUN names, as the driver reads them.
    out.keys = await result.keys();
    const found = await result;
    out.hits = found.records.map((r) => {
      const node = r.get("node");
      const score = r.get("score");
      return {
        isNode: neo4j.isNode(node),
        labels: node.labels,
        title: node.properties.title,
        body: node.properties.body,
        score: score,
        scoreIsInteger: neo4j.isInt(score),
      };
    });
    try {
      await session.run("CALL db.index.fulltext.queryNodes('no_such_index', 'graph') YIELD node");
      out.unknown = null;
    } catch (e) {
      out.unknown = { code: e.code, message: e.message };
    }
  } finally {
    await session.close();
    await driver.close();
  }
  console.log(JSON.stringify(out));
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
"""


#: The stand-in embedding model's dimensions.
_DIMENSIONS = 8


def _meaning(text: str) -> list[float]:
    """A text's stand-in vector: its words, each counted in the dimension its hash names."""
    vector = [0.0] * _DIMENSIONS
    for word in text.lower().split():
        vector[zlib.crc32(word.strip(".,").encode()) % _DIMENSIONS] += 1.0
    return vector if any(vector) else [1.0] + [0.0] * (_DIMENSIONS - 1)


class _Embeddings(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        body = json.dumps({"data": [{"embedding": _meaning(t)} for t in asked["input"]]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base's name
        return None


@contextmanager
def _embedding_model() -> Iterator[str]:
    """The stand-in embedding model a natural_language column needs, served on loopback; yields
    its base address."""
    served = ThreadingHTTPServer(("127.0.0.1", 0), _Embeddings)
    thread = Thread(target=served.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{served.server_address[1]}/v1"
    finally:
        served.shutdown()
        served.server_close()
        thread.join()


def _config(sqlite_path: str, embedding_url: str) -> dict:
    def col(name: str, data_type: str) -> dict:
        return {
            "name": name,
            "data_type": data_type,
            "visible_to": [_ADMIN],
            "is_primary_key": name == "id",
        }

    return {
        "vector_models": [
            {
                "id": "stub-8d",
                "provider": "openai",
                "dimensions": _DIMENSIONS,
                "base_url": embedding_url,
            }
        ],
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "library", "description": "Articles"}],
        "sources": [{"id": "lib", "type": "sqlite", "path": sqlite_path}],
        "tables": [
            {
                "source_id": "lib",
                "table": "articles",
                "schema": "default",
                "domain_id": "library",
                "columns": [col("id", "integer"), col("title", "varchar"), col("body", "varchar")],
            }
        ],
        # org_admin is a standard role: no role of the test's own.
        "roles": [],
    }


async def _send(srv, method: str, path: str, body: dict | None = None) -> dict:
    async with httpx.AsyncClient(base_url=srv.base_url, timeout=srv.request_timeout + 600) as c:
        resp = await c.request(method, path, json=body, headers={"X-Provisa-Role": _ADMIN})
    assert resp.status_code == 200, (
        f"{method} {path}: {resp.text}\n{srv.dump_stderr_debug()[-6000:]}"
    )
    return resp.json()


async def _tag_body(srv) -> None:
    tables = await _send(srv, "POST", "/admin/graphql", {"query": "{ tables { id tableName } }"})
    ids = {t["tableName"]: int(t["id"]) for t in tables["data"]["tables"]}
    mutation = (
        'assignTag(input: {tagId: "natural_language", objectType: "column", '
        f'tableId: {ids["articles"]}, columnName: "body"}})'
    )
    body = await _send(
        srv,
        "POST",
        "/admin/graphql",
        {"query": "mutation { " + mutation + " { success message } }"},
    )
    assert "errors" not in body, body
    (result,) = body["data"].values()
    assert result["success"], result["message"]


def _searched(srv) -> list[dict]:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": "select * from provisa.search_text('graph', 5, '', '')", "role": _ADMIN},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=srv.request_timeout + 60,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sql"]


def _await_embedded(srv) -> None:
    """Until the tagged column is searched: tagging starts its embedding in the background."""
    deadline = time.monotonic() + 180
    while not [r for r in _searched(srv) if r["not_searched"] is None and r["typed"] is None]:
        assert time.monotonic() < deadline, (_searched(srv), srv.dump_stderr_debug()[-6000:])
        time.sleep(2)


@pytest.fixture(scope="module")
def driver_dir(tmp_path_factory) -> Path:
    """The Neo4j JavaScript driver, installed for this run."""
    for tool in ("node", "npm"):
        assert shutil.which(tool), f"{tool} is required to run the Neo4j JavaScript driver"
    work = tmp_path_factory.mktemp("neo4j_js")
    subprocess.run(
        ["npm", "install", "--no-audit", "--no-fund", "--silent", "--no-save", _DRIVER],
        cwd=work,
        check=True,
        timeout=600,
    )
    (work / "run.js").write_text(_SCRIPT)
    return work


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    work = tmp_path_factory.mktemp("bolt_fulltext")
    db = work / "lib.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY, title TEXT, body TEXT)")
        conn.executemany("INSERT INTO articles VALUES (?, ?, ?)", _ARTICLES)
    config = work / "bolt_fulltext.yaml"
    with _embedding_model() as embedding_url:
        config.write_text(yaml.safe_dump(_config(str(db), embedding_url)))
        srv = IsolatedServer(
            _ORG,
            engine="duckdb",
            enable_bolt=True,
            config=str(config),
            control_plane="own",
            materialize_store_url=f"duckdb:///{work / 'store.duckdb'}",
        )
        srv.start(timeout=240)
        try:
            asyncio.run(_tag_body(srv))
            _await_embedded(srv)
            yield srv
        finally:
            srv.stop_process()
            asyncio.run(drop_org_schema(_ORG))


@pytest.fixture(scope="module")
def answered(server, driver_dir) -> dict:
    run = subprocess.run(
        ["node", "run.js", f"bolt://127.0.0.1:{server.bolt_port}", _ADMIN],
        cwd=driver_dir,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert run.returncode == 0, (
        f"driver run failed:\n{run.stdout}\n{run.stderr}\n{server.dump_stderr_debug()[-6000:]}"
    )
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_the_driver_finds_the_text_index_on_its_label_and_property(answered):
    (index,) = [i for i in answered["indexes"] if "Articles" in i["labelsOrTypes"]]
    assert index["type"] == "FULLTEXT" and index["entityType"] == "NODE", index
    assert index["properties"] == ["body"], index
    assert index["name"] == answered["index"]


def test_query_nodes_answers_nodes_and_float_scores_best_first(answered):
    assert answered["keys"] == ["node", "score"]
    hits = answered["hits"]
    assert 0 < len(hits) <= 2, hits
    assert all(h["isNode"] and "Articles" in h["labels"] for h in hits), hits
    assert all(isinstance(h["score"], float | int) and not h["scoreIsInteger"] for h in hits)
    scores = [h["score"] for h in hits]
    assert scores == sorted(scores, reverse=True), hits
    assert all("graph" in h["body"].lower() for h in hits), hits
    assert {h["title"] for h in hits} <= {"Graphs", "Search"}, hits


def test_an_unknown_index_fails_as_neo4j_fails_it(answered):
    unknown = answered["unknown"]
    assert unknown is not None
    assert unknown["code"] == "Neo.ClientError.Procedure.ProcedureCallFailed", unknown
    assert "There is no such fulltext schema index: no_such_index" in unknown["message"]
