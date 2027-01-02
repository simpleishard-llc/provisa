# Copyright (c) 2026 Kenneth Stott
# Canary: 9d41c6a2-7e58-4b13-8f0a-c3e2b5d7a194
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Views created, changed and removed with system commands on a running server (REQ-2447).

One server over the harness's PostgreSQL database and a SQLite file the test writes:

- ``CALL provisa.create_view`` over SQL and over Cypher registers a plain view, not materialized,
  whose rows read back over SQL and over Cypher;
- ``provisa.update_view`` replaces its SELECT and ``provisa.remove_view`` removes it;
- a role the commands are not granted to is refused, and a view the Views page's save refuses (one
  that reads itself through another view) is refused by name; neither stores anything.

Lands on the TEST instance only: one real server over a database the harness creates."""

from __future__ import annotations

import os
import sqlite3

import httpx
import pytest

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ADMIN = "org_admin"
_TIMEOUT = 120.0
_DOMAIN = "zoo"


@pytest.fixture(scope="module")
def birds(tmp_path_factory):
    path = tmp_path_factory.mktemp("sqlite") / "birds.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE birds (id INTEGER PRIMARY KEY, name TEXT, kind TEXT)")
    db.executemany(
        "INSERT INTO birds VALUES (?, ?, ?)",
        [(1, "owl", "raptor"), (2, "wren", "songbird"), (3, "hawk", "raptor")],
    )
    db.commit()
    db.close()
    return path


@pytest.fixture(scope="module")
def server(birds):
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            # A domains list given here replaces the harness's, so it names sales too.
            "domains": [
                {"id": "sales", "description": "boot harness"},
                {"id": _DOMAIN, "description": "boot harness"},
            ],
            "roles": [
                {
                    "id": "reader",
                    "description": "Runs commands; creates no view.",
                    "capabilities": ["query_development", "command_execution"],
                    "domain_access": ["*"],
                },
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        _register_birds(boot, birds)
        yield boot
    finally:
        boot.cleanup()


def _url(boot, path: str) -> str:
    return f"http://127.0.0.1:{boot.ports['http']}{path}"


def _admin(boot, document: str, variables: dict | None = None) -> dict:
    resp = httpx.post(
        _url(boot, "/admin/graphql"),
        json={"query": document, "variables": variables or {}},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=_TIMEOUT,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body["errors"]
    return body["data"]


def _register_birds(boot, path) -> None:
    """A SQLite source over ``path`` with its birds registered in zoo as ``birds``, as the
    Sources page and Register Table form do."""
    made = _admin(
        boot,
        f'mutation {{ createSource(input: {{id: "aviary", type: "sqlite", path: "{path}"}}) '
        "{ success message } }",
    )["createSource"]
    assert made["success"], made
    [schema, *_] = _admin(boot, '{ availableSchemas(sourceId: "aviary") }')["availableSchemas"]
    registered = _admin(
        boot,
        "mutation($input: TableInput!) { registerTable(input: $input) { success message } }",
        {
            "input": {
                "sourceId": "aviary",
                "domainId": _DOMAIN,
                "schemaName": schema,
                "tableName": "birds",
                "columns": [
                    {"name": c, "visibleTo": ["reader", _ADMIN]} for c in ("id", "name", "kind")
                ],
            }
        },
    )["registerTable"]
    assert registered["success"], registered


def _post(boot, path: str, body: dict, role: str) -> httpx.Response:
    return httpx.post(
        _url(boot, path), json=body, headers={"X-Provisa-Role": role}, timeout=_TIMEOUT
    )


def _sql(boot, sql: str, role: str = _ADMIN) -> httpx.Response:
    return _post(boot, "/data/sql", {"sql": sql}, role)


def _cypher(boot, query: str, role: str = _ADMIN) -> httpx.Response:
    return _post(boot, "/data/cypher", {"query": query, "variables": {}}, role)


def _call(command: str, *args: str | None, quote: str = "''") -> str:
    """A CALL of the command; SQL doubles a quote inside a literal, Cypher escapes it."""
    text = ("null" if a is None else "'" + a.replace("'", quote) + "'" for a in args)
    return f"CALL provisa.{command}({', '.join(text)})"


def _rows(resp: httpx.Response) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["sql"]


def _views(boot) -> dict[str, dict]:
    listed = _admin(boot, "{ tables { id tableName sourceId domainId viewSql materialize } }")
    return {t["tableName"]: t for t in listed["tables"] if t["viewSql"]}


def _label(boot, view: str) -> str:
    """The Cypher label the view is served as ("Zoo:Raptors"), written after a variable's colon."""
    [row] = _rows(_sql(boot, _call("cypher_field_names", _DOMAIN, view)))
    return row["label"]


def _names_over_sql(boot, view: str) -> list[str]:
    rows = _rows(_sql(boot, f"SELECT name FROM {_DOMAIN}.{view} ORDER BY name"))
    return [r["name"] for r in rows]


def _names_over_cypher(boot, view: str) -> list[str]:
    resp = _cypher(boot, f"MATCH (b:{_label(boot, view)}) RETURN b.name AS name ORDER BY b.name")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["columns"] == ["name"], body
    # /data/cypher answers each row as an object keyed by its column.
    return [row["name"] for row in body["rows"]]


_RAPTORS = "SELECT id, name FROM birds WHERE kind = 'raptor'"


@pytest.mark.parametrize(("surface", "view"), [("sql", "raptors_sql"), ("cypher", "raptors_cy")])
def test_a_view_created_by_command_reads_back_over_sql_and_cypher(server, surface, view):
    if surface == "sql":
        [row] = _rows(_sql(server, _call("create_view", view, _DOMAIN, _RAPTORS)))
        assert (row["name"], row["domain"], row["status"]) == (view, _DOMAIN, "created")
    else:
        made = _cypher(server, _call("create_view", view, _DOMAIN, _RAPTORS, quote="\\'"))
        assert made.status_code == 200, made.text

    stored = _views(server)[view]
    assert (stored["sourceId"], stored["domainId"], stored["viewSql"]) == (
        "__derived__",
        _DOMAIN,
        _RAPTORS,
    )
    assert stored["materialize"] is False
    assert _names_over_sql(server, view) == ["hawk", "owl"]
    assert _names_over_cypher(server, view) == ["hawk", "owl"]


def test_update_replaces_the_select_and_remove_removes_the_view(server):
    _rows(_sql(server, _call("create_view", "edited", _DOMAIN, _RAPTORS)))
    songbirds = "SELECT id, name FROM birds WHERE kind = 'songbird'"
    [row] = _rows(_sql(server, _call("update_view", "edited", None, songbirds)))
    assert row["status"] == "updated"
    assert _names_over_sql(server, "edited") == ["wren"]

    [row] = _rows(_sql(server, _call("remove_view", "edited")))
    assert row["status"] == "removed"
    assert "edited" not in _views(server)


def test_a_role_without_the_command_is_refused_and_nothing_is_stored(server):
    refused = _sql(server, _call("create_view", "not_mine", _DOMAIN, _RAPTORS), role="reader")
    assert refused.status_code != 200 or "errors" in refused.json(), refused.text
    assert "not_mine" not in _views(server)


def test_a_view_the_page_refuses_is_refused_by_name_and_not_stored(server):
    _rows(_sql(server, _call("create_view", "loop_a", _DOMAIN, "SELECT id, name FROM birds")))
    _rows(_sql(server, _call("create_view", "loop_b", _DOMAIN, "SELECT id FROM loop_a")))

    refused = _sql(server, _call("update_view", "loop_a", None, "SELECT id FROM loop_b"))
    assert refused.status_code == 409, refused.text
    assert "commands.view_change_refused" in refused.text
    assert "schema.view_reads_itself" in refused.text
    assert _views(server)["loop_a"]["viewSql"] == "SELECT id, name FROM birds"
