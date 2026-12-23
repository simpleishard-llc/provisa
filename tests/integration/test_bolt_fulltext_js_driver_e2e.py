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

One isolated server (DuckDB engine, a SQLite source, a control plane of its own) registers an
articles table whose body column is tagged ``natural_language``. The driver lists the full-text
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
from pathlib import Path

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
    const found = await session.run(
      "CALL db.index.fulltext.queryNodes($index, $query, {limit: 2}) YIELD node, score " +
        "RETURN node, score",
      { index: out.index, query: "graph AND NOT pasta" }
    );
    out.keys = found.keys;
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


def _config(sqlite_path: str) -> dict:
    def col(name: str, data_type: str) -> dict:
        return {
            "name": name,
            "data_type": data_type,
            "visible_to": [_ADMIN],
            "is_primary_key": name == "id",
        }

    return {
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
    config.write_text(yaml.safe_dump(_config(str(db))))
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
