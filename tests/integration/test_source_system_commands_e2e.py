# Copyright (c) 2026 Kenneth Stott
# Canary: e8f9e440-48b4-49fe-a598-8bd0aa3c1562
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Sources registered, changed and removed with system commands on a running server (REQ-1008,
amended 2026-12-02).

One server over the harness's PostgreSQL database and a SQLite file the test writes:

- ``CALL provisa.register_source`` over SQL registers a SQLite source that reads back from the
  admin API exactly as one created through ``createSource`` does; ``provisa.update_source``
  changes it and ``provisa.remove_source`` removes it;
- a role the commands are not granted to is refused on SQL and Cypher, and nothing is stored;
- a password given as a literal is refused by name, and nothing is stored;
- a source whose connection the build refuses is refused by name before it is stored.

Lands on the TEST instance only: one real server over a database the harness creates."""

from __future__ import annotations

import json
import os
import sqlite3

import httpx
import pytest

from provisa.core.port_lease import lease_ports
from tests import source_login
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ADMIN = "org_admin"
_TIMEOUT = 120.0

#: What the admin API reads back of a source, every field but its id.
_FIELDS = (
    "type host port database username dialect path description mappingJson federationHintsJson "
    "passwordRef changeSignal cacheEnabled cacheTtl replicate region loadProtected offPeakWindow "
    "offPeakTz maxLiveConcurrency sentinelPath downloadFrom freshnessGate gqlNamingConvention "
    "allowedDomains isSystem"
)


@pytest.fixture(scope="module")
def birds(tmp_path_factory):
    path = tmp_path_factory.mktemp("sqlite") / "birds.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE birds (id INTEGER PRIMARY KEY, name TEXT)")
    db.executemany("INSERT INTO birds VALUES (?, ?)", [(1, "owl"), (2, "wren")])
    db.commit()
    db.close()
    return path


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "domains": [{"id": "sales", "description": "boot harness"}],
            "roles": [
                {
                    "id": "reader",
                    "description": "Runs commands; registers no source.",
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
        yield boot
    finally:
        boot.cleanup()


def _url(boot, path: str) -> str:
    return f"http://127.0.0.1:{boot.ports['http']}{path}"


def _admin(boot, document: str) -> dict:
    resp = httpx.post(
        _url(boot, "/admin/graphql"),
        json={"query": document},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=_TIMEOUT,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body["errors"]
    return body["data"]


def _sources(boot) -> dict[str, dict]:
    return {s["id"]: s for s in _admin(boot, "{ sources { id " + _FIELDS + " } }")["sources"]}


def _sql(boot, sql: str, role: str = _ADMIN) -> httpx.Response:
    return httpx.post(
        _url(boot, "/data/sql"),
        json={"sql": sql},
        headers={"X-Provisa-Role": role},
        timeout=_TIMEOUT,
    )


def _cypher(boot, query: str, role: str) -> httpx.Response:
    return httpx.post(
        _url(boot, "/data/cypher"),
        json={"query": query, "variables": {}},
        headers={"X-Provisa-Role": role},
        timeout=_TIMEOUT,
    )


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _rows(resp: httpx.Response) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["sql"]


def test_a_source_registered_by_command_reads_back_as_one_registered_on_the_page(server, birds):
    by_page = _admin(
        server,
        f'mutation {{ createSource(input: {{id: "birds_page", type: "sqlite", path: "{birds}", '
        f'description: "Birds"}}) {{ success message }} }}',
    )["createSource"]
    assert by_page["success"], by_page

    settings = json.dumps({"path": str(birds), "description": "Birds"})
    [row] = _rows(
        _sql(server, f"CALL provisa.register_source('birds_cmd', 'sqlite', {_text(settings)})")
    )
    assert (row["id"], row["type"], row["status"]) == ("birds_cmd", "sqlite", "registered")

    stored = _sources(server)
    assert stored["birds_cmd"] == {**stored["birds_page"], "id": "birds_cmd"}


def test_update_changes_the_source_and_remove_removes_it(server, birds):
    settings = json.dumps({"path": str(birds)})
    _rows(_sql(server, f"CALL provisa.register_source('birds_edit', 'sqlite', {_text(settings)})"))

    change = json.dumps({"description": "Owls and wrens", "cacheTtl": 120})
    [row] = _rows(_sql(server, f"CALL provisa.update_source('birds_edit', {_text(change)})"))
    assert row["status"] == "updated"
    edited = _sources(server)["birds_edit"]
    assert (edited["description"], edited["cacheTtl"], edited["path"]) == (
        "Owls and wrens",
        120,
        str(birds),
    )

    [row] = _rows(_sql(server, "CALL provisa.remove_source('birds_edit')"))
    assert row["status"] == "removed"
    assert "birds_edit" not in _sources(server)


def test_a_role_not_granted_the_commands_is_refused_on_sql_and_cypher(server, birds):
    settings = _text(json.dumps({"path": str(birds)}))
    call = f"CALL provisa.register_source('birds_reader', 'sqlite', {settings})"
    in_sql = _sql(server, call, role="reader")
    assert in_sql.status_code != 200, in_sql.text
    in_cypher = _cypher(server, call, role="reader")
    assert in_cypher.status_code != 200, in_cypher.text
    assert "Unknown command" in in_cypher.text, in_cypher.text
    assert "birds_reader" not in _sources(server)


def test_a_literal_password_is_refused_by_name_and_nothing_is_stored(server):
    settings = json.dumps(
        {"host": _PG_HOST, "port": _PG_PORT, "database": server.database, "password": "provisa"}
    )
    resp = _sql(server, f"CALL provisa.register_source('pg_lit', 'postgresql', {_text(settings)})")
    assert resp.status_code != 200, resp.text
    assert "password is a secret" in resp.text, resp.text
    assert "pg_lit" not in _sources(server)


def test_a_source_the_build_refuses_is_refused_before_it_is_stored(server):
    (dead_port,) = lease_ports(1)
    settings = json.dumps(
        # REQ-2387: the source signs in as the source login, not the control plane's.
        {
            "host": _PG_HOST,
            "port": dead_port,
            "database": server.database,
            "username": source_login.USER,
        }
    )
    resp = _sql(server, f"CALL provisa.register_source('pg_dead', 'postgresql', {_text(settings)})")
    assert resp.status_code != 200, resp.text
    assert "connection validation failed" in resp.text, resp.text
    assert "pg_dead" not in _sources(server)
