# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 4c921b43-1314-466b-9d24-f3c5f0db79ea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationships created, changed and removed with system commands on a running server (REQ-1008,
amended 2026-12-02).

One server over the harness's PostgreSQL database and a SQLite file the test writes:

- ``CALL provisa.create_relationship`` over SQL and Cypher creates a relationship that reads back
  from the admin API exactly as one created through ``createRelationship``, as the Relationships
  page creates it; ``provisa.update_relationship`` changes it and ``provisa.remove_relationship``
  removes it;
- a role the commands are not granted to is refused on SQL and Cypher, and nothing is stored;
- a relationship the build refuses (a kind that is neither identity nor association, a name
  another relationship holds) is refused by name before it is stored.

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

#: What the admin API reads back of a relationship, but its id, ends and the names derived from
#: its alias.
_FIELDS = (
    "sourceColumn targetColumn cardinality materialize refreshInterval targetFunctionName "
    "functionArg graphqlAlias disableCypher sameEntity relationKind relationKindConfirmed "
    "viaTableId viaSourceColumn viaTargetColumn viaTypeColumn viaTypeValue viaLabelSource shape"
)


@pytest.fixture(scope="module")
def birds(tmp_path_factory):
    path = tmp_path_factory.mktemp("sqlite") / "birds.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE birds (id INTEGER PRIMARY KEY, name TEXT)")
    db.execute("CREATE TABLE sightings (id INTEGER PRIMARY KEY, bird_id INTEGER)")
    db.executemany("INSERT INTO birds VALUES (?, ?)", [(1, "owl"), (2, "wren")])
    db.executemany("INSERT INTO sightings VALUES (?, ?)", [(1, 1), (2, 1), (3, 2)])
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
            # The harness's own config registers sales.orders in sales: a domains list given here
            # replaces the harness's, so it names sales too.
            "domains": [
                {"id": "sales", "description": "boot harness"},
                {"id": "zoo", "description": "boot harness"},
            ],
            "roles": [
                {
                    "id": "reader",
                    "description": "Runs commands; creates no relationship.",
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


def _tables(boot, source_id: str, path) -> str:
    """A SQLite source over ``path`` with its birds and sightings registered in zoo under
    ``<source_id>_birds`` and ``<source_id>_sightings``, as the Sources page and Register Table
    form do; the schema they are in."""
    made = _admin(
        boot,
        f'mutation {{ createSource(input: {{id: "{source_id}", type: "sqlite", path: "{path}"}}) '
        "{ success message } }",
    )["createSource"]
    assert made["success"], made
    [schema, *_] = _admin(boot, f'{{ availableSchemas(sourceId: "{source_id}") }}')[
        "availableSchemas"
    ]
    for table, columns in (("birds", ("id", "name")), ("sightings", ("id", "bird_id"))):
        registered = _admin(
            boot,
            "mutation($input: TableInput!) { registerTable(input: $input) { success message } }",
            {
                "input": {
                    "sourceId": source_id,
                    "domainId": "zoo",
                    "schemaName": schema,
                    "tableName": table,
                    "alias": f"{source_id}_{table}",
                    "columns": [{"name": c, "visibleTo": ["reader", "org_admin"]} for c in columns],
                }
            },
        )["registerTable"]
        assert registered["success"], registered
    return schema


def _relationships(boot) -> dict[str, dict]:
    held = _admin(
        boot,
        "{ relationships { id alias sourceTableId targetTableId sourceTableName targetTableName "
        + _FIELDS
        + " } }",
    )
    return {r["id"]: r for r in held["relationships"]}


def _post(boot, path: str, body: dict, role: str) -> httpx.Response:
    return httpx.post(
        _url(boot, path), json=body, headers={"X-Provisa-Role": role}, timeout=_TIMEOUT
    )


def _sql(boot, sql: str, role: str = _ADMIN) -> httpx.Response:
    return _post(boot, "/data/sql", {"sql": sql}, role)


def _cypher(boot, query: str, role: str = _ADMIN) -> httpx.Response:
    return _post(boot, "/data/cypher", {"query": query, "params": {}}, role)


def _text(value: str | None) -> str:
    return "null" if value is None else "'" + value.replace("'", "''") + "'"


def _call(command: str, *args: str | None) -> str:
    return f"CALL provisa.{command}({', '.join(_text(a) for a in args)})"


def _rows(resp: httpx.Response) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["sql"]


def _create(source_id: str, schema: str, name: str, kind: str | None, alias: str) -> str:
    return _call(
        "create_relationship",
        name,
        f"{source_id}.{schema}.sightings",
        "bird_id",
        f"{source_id}.{schema}.birds",
        "id",
        kind,
        json.dumps({"cardinality": "many-to-one", "alias": alias}),
    )


def _without_ends(rel: dict) -> dict:
    return {
        k: v
        for k, v in rel.items()
        if k
        not in (
            "id",
            "alias",
            "sourceTableId",
            "targetTableId",
            "sourceTableName",
            "targetTableName",
            # Derived from the target table's own GraphQL field (derive_graphql_alias), so it
            # differs per source here; each source's value is asserted on its own.
            "graphqlAlias",
        )
    }


def _table_ids(boot) -> dict[tuple[str, str], int]:
    """Each registered table's id by its source and table name."""
    held = _admin(boot, "{ tables { id sourceId tableName } }")["tables"]
    return {(t["sourceId"], t["tableName"]): t["id"] for t in held}


def test_a_relationship_created_by_command_reads_back_as_one_created_on_the_page(server, birds):
    page_schema = _tables(server, "rel_page", birds)
    sql_schema = _tables(server, "rel_sql", birds)
    cypher_schema = _tables(server, "rel_cypher", birds)

    by_page = _admin(
        server,
        "mutation($input: RelationshipInput!) { createRelationship(input: $input) "
        "{ success message } }",
        {
            "input": {
                "id": "page_sightings",
                "sourceTableId": "rel_page_sightings",
                "targetTableId": "rel_page_birds",
                "sourceColumn": "bird_id",
                "targetColumn": "id",
                "cardinality": "many-to-one",
                "materialize": False,
                "refreshInterval": 300,
                "targetFunctionName": None,
                "functionArg": None,
                "alias": "SEEN_PAGE",
                "graphqlAlias": None,
                "disableCypher": False,
                "sameEntity": False,
                "relationKind": "association",
                "viaTable": "",
                "viaSourceColumn": "",
                "viaTargetColumn": "",
                "viaTypeColumn": None,
                "viaTypeValue": None,
                "viaLabelSource": "",
                "parameters": [],
            }
        },
    )["createRelationship"]
    assert by_page["success"], by_page

    [row] = _rows(
        _sql(server, _create("rel_sql", sql_schema, "sql_sightings", "association", "SEEN_SQL"))
    )
    assert (row["id"], row["name"], row["kind"], row["status"]) == (
        "sql_sightings",
        "SEEN_SQL",
        "association",
        "created",
    )
    in_cypher = _cypher(
        server,
        _create("rel_cypher", cypher_schema, "cypher_sightings", "association", "SEEN_CYPHER"),
    )
    assert in_cypher.status_code == 200, in_cypher.text

    held = _relationships(server)
    ids = _table_ids(server)
    page = held["page_sightings"]
    # sourceTableName and targetTableName are the registered tables' own names (schema_query
    # `relationships`), the same for every source here; the ids tell the sources apart.
    # graphqlAlias is derived from the target table's GraphQL field (rel_<x>_birds, many-to-one),
    # so each source reads back its own: the same derivation for every path.
    for name, source_id, graphql_alias in (
        ("page_sightings", "rel_page", "relPageBird"),
        ("sql_sightings", "rel_sql", "relSqlBird"),
        ("cypher_sightings", "rel_cypher", "relCypherBird"),
    ):
        made = held[name]
        assert (
            made["sourceTableId"],
            made["targetTableId"],
            made["sourceTableName"],
            made["targetTableName"],
            made["graphqlAlias"],
        ) == (
            ids[(source_id, "sightings")],
            ids[(source_id, "birds")],
            "sightings",
            "birds",
            graphql_alias,
        )
        assert _without_ends(made) == _without_ends(page)
    assert page_schema == sql_schema == cypher_schema


def test_update_changes_the_relationship_and_remove_removes_it(server, birds):
    schema = _tables(server, "rel_edit", birds)
    _rows(_sql(server, _create("rel_edit", schema, "edit_sightings", None, "SEEN_EDIT")))
    assert _relationships(server)["edit_sightings"]["relationKindConfirmed"] is False

    [row] = _rows(
        _sql(
            server,
            _call(
                "update_relationship",
                "edit_sightings",
                None,
                None,
                None,
                None,
                "identity",
                json.dumps({"refreshInterval": 60}),
            ),
        )
    )
    assert (row["status"], row["kind"]) == ("updated", "identity")
    edited = _relationships(server)["edit_sightings"]
    assert (edited["relationKind"], edited["relationKindConfirmed"]) == ("identity", True)
    assert (edited["refreshInterval"], edited["alias"], edited["cardinality"]) == (
        60,
        "SEEN_EDIT",
        "many-to-one",
    )

    [row] = _rows(_sql(server, _call("remove_relationship", "edit_sightings")))
    assert row["status"] == "removed"
    assert "edit_sightings" not in _relationships(server)


def test_a_role_not_granted_the_commands_is_refused_on_sql_and_cypher(server, birds):
    schema = _tables(server, "rel_reader", birds)
    call = _create("rel_reader", schema, "reader_sightings", "association", "SEEN_READER")
    in_sql = _sql(server, call, role="reader")
    assert in_sql.status_code != 200, in_sql.text
    in_cypher = _cypher(server, call, role="reader")
    assert in_cypher.status_code != 200, in_cypher.text
    assert "Unknown command" in in_cypher.text, in_cypher.text
    assert "reader_sightings" not in _relationships(server)


def test_a_relationship_the_build_refuses_is_refused_before_it_is_stored(server, birds):
    schema = _tables(server, "rel_refused", birds)
    resp = _sql(server, _create("rel_refused", schema, "odd_sightings", "sibling", "SEEN_ODD"))
    assert resp.status_code != 200, resp.text
    assert "Invalid relationship kind: 'sibling'" in resp.text, resp.text
    assert "odd_sightings" not in _relationships(server)

    _rows(_sql(server, _create("rel_refused", schema, "once_sightings", None, "SEEN_ONCE")))
    again = _sql(server, _create("rel_refused", schema, "once_sightings", None, "SEEN_AGAIN"))
    assert again.status_code != 200, again.text
    assert "once_sightings" in again.text, again.text
    assert _relationships(server)["once_sightings"]["alias"] == "SEEN_ONCE"
