# Copyright (c) 2026 Kenneth Stott
# Canary: 4356d47c-144e-46ca-9d8a-113ede318d95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Tables registered, changed and removed with system commands on a running server (REQ-1008,
amended 2026-12-02).

One server over the harness's PostgreSQL database and a SQLite file the test writes:

- ``CALL provisa.register_table`` over SQL registers a table of a SQLite source that reads back
  from the admin API exactly as one registered through ``registerTable`` does;
  ``provisa.update_table`` changes it and ``provisa.remove_table`` removes it;
- a role the commands are not granted to is refused on SQL and Cypher, and nothing is stored;
- a table whose name another table of its domain uses is refused by name before it is stored.

Lands on the TEST instance only: one real server over a database the harness creates."""

from __future__ import annotations

import json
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

#: What the admin API reads back of a table, every field but its id, source and domain.
_FIELDS = (
    "schemaName tableName alias description cacheTtl replicate rowMaterialize loadProtected "
    "offPeakWindow offPeakTz gqlNamingConvention watermarkColumn writeOps "
    "rootFields { selectByPk selectAggregate } uniqueConstraints { name columns } "
    "columns { columnName visibleTo alias description dataType scope isPrimaryKey "
    "isForeignKey isAlternateKey path embedding }"
)

_COLUMNS = [
    {"name": "id", "visibleTo": ["reader", "org_admin"], "description": "Bird id"},
    {"name": "name", "visibleTo": ["reader", "org_admin"], "alias": "bird_name"},
]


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
            "domains": [
                {"id": "sales", "description": "boot harness"},
                {"id": "zoo", "description": "boot harness"},
                {"id": "aviary", "description": "boot harness"},
                # REQ-2248: a table removed in aviary is retired and keeps its name there, so the
                # refused-name case holds a domain of its own.
                {"id": "roost", "description": "boot harness"},
            ],
            "roles": [
                {
                    "id": "reader",
                    "description": "Runs commands; registers no table.",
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


def _source(boot, source_id: str, path) -> str:
    """A SQLite source over ``path``, created as the Sources page creates it; its schema."""
    made = _admin(
        boot,
        f'mutation {{ createSource(input: {{id: "{source_id}", type: "sqlite", path: "{path}"}}) '
        "{ success message } }",
    )["createSource"]
    assert made["success"], made
    [schema, *_] = _admin(boot, f'{{ availableSchemas(sourceId: "{source_id}") }}')[
        "availableSchemas"
    ]
    return schema


def _tables(boot) -> list[dict]:
    return _admin(boot, "{ tables { id sourceId domainId " + _FIELDS + " } }")["tables"]


def _table(boot, source_id: str) -> dict | None:
    held = [t for t in _tables(boot) if t["sourceId"] == source_id]
    assert len(held) <= 1, held
    return held[0] if held else None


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


def _text(value: str | None) -> str:
    return "null" if value is None else "'" + value.replace("'", "''") + "'"


def _call(command: str, *args: str | None) -> str:
    return f"CALL provisa.{command}({', '.join(_text(a) for a in args)})"


def _rows(resp: httpx.Response) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["sql"]


def _without_address(table: dict) -> dict:
    return {k: v for k, v in table.items() if k not in ("id", "sourceId", "domainId")}


def test_a_table_registered_by_command_reads_back_as_one_registered_on_the_form(server, birds):
    schema = _source(server, "birds_page", birds)
    assert _source(server, "birds_cmd", birds) == schema

    columns = ", ".join(
        "{" + ", ".join(f"{k}: {json.dumps(v)}" for k, v in column.items()) + "}"
        for column in _COLUMNS
    )
    by_form = _admin(
        server,
        f'mutation {{ registerTable(input: {{sourceId: "birds_page", domainId: "sales", '
        f'schemaName: "{schema}", tableName: "birds", description: "Birds", cacheTtl: 60, '
        f"columns: [{columns}]}}) {{ success message }} }}",
    )["registerTable"]
    assert by_form["success"], by_form

    settings = json.dumps({"description": "Birds", "cacheTtl": 60})
    [row] = _rows(
        _sql(
            server,
            _call(
                "register_table",
                "birds_cmd",
                schema,
                "birds",
                "zoo",
                json.dumps(_COLUMNS),
                settings,
            ),
        )
    )
    assert (row["source_id"], row["table_name"], row["status"]) == (
        "birds_cmd",
        "birds",
        "registered",
    )

    page, command = _table(server, "birds_page"), _table(server, "birds_cmd")
    assert page is not None and command is not None
    assert (page["domainId"], command["domainId"]) == ("sales", "zoo")
    assert _without_address(command) == _without_address(page)


def test_update_changes_the_table_and_remove_removes_it(server, birds):
    schema = _source(server, "birds_edit", birds)
    _rows(
        _sql(
            server,
            _call("register_table", "birds_edit", schema, "birds", "aviary", json.dumps(_COLUMNS)),
        )
    )

    change = json.dumps({"description": "Owls and wrens", "cacheTtl": 120})
    column = json.dumps([{"name": "name", "description": "What it is called"}])
    [row] = _rows(
        _sql(server, _call("update_table", "birds_edit", schema, "birds", None, column, change))
    )
    assert row["status"] == "updated"
    edited = _table(server, "birds_edit")
    assert edited is not None
    assert (edited["description"], edited["cacheTtl"], edited["domainId"]) == (
        "Owls and wrens",
        120,
        "aviary",
    )
    by_name = {c["columnName"]: c for c in edited["columns"]}
    assert by_name["name"]["description"] == "What it is called"
    assert by_name["name"]["alias"] == "bird_name"
    assert by_name["id"]["description"] == "Bird id"

    [row] = _rows(_sql(server, _call("remove_table", "birds_edit", schema, "birds")))
    assert row["status"] == "removed"
    assert _table(server, "birds_edit") is None


def test_a_role_not_granted_the_commands_is_refused_on_sql_and_cypher(server, birds):
    schema = _source(server, "birds_reader", birds)
    call = _call("register_table", "birds_reader", schema, "birds", "aviary", json.dumps(_COLUMNS))
    in_sql = _sql(server, call, role="reader")
    assert in_sql.status_code != 200, in_sql.text
    in_cypher = _cypher(server, call, role="reader")
    assert in_cypher.status_code != 200, in_cypher.text
    assert "Unknown command" in in_cypher.text, in_cypher.text
    assert _table(server, "birds_reader") is None


def test_a_table_whose_name_its_domain_uses_is_refused_before_it_is_stored(server, birds):
    schema = _source(server, "birds_one", birds)
    assert _source(server, "birds_two", birds) == schema
    [row] = _rows(
        _sql(
            server,
            _call("register_table", "birds_one", schema, "birds", "roost", json.dumps(_COLUMNS)),
        )
    )
    assert row["status"] == "registered"

    resp = _sql(
        server,
        _call("register_table", "birds_two", schema, "birds", "roost", json.dumps(_COLUMNS)),
    )
    assert resp.status_code != 200, resp.text
    assert "is already used in domain 'roost'" in resp.text, resp.text
    assert _table(server, "birds_two") is None
