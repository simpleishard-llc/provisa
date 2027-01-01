# Copyright (c) 2026 Kenneth Stott
# Canary: b1186112-47cd-41e7-8dc7-0112fda6e096
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1946 (amended 2026-12-12, PROSE COLUMNS ARE NATURAL LANGUAGE BY DEFAULT), REQ-2282: a
Salesforce object's prose fields are found under the names each real reader serves them by, and
are searched by meaning once the object is registered: its ``Id`` is its key with no one marking it.

The ``test`` instance: one isolated server on DuckDB, which reads Salesforce through the real
pgwire-salesforce server, and one on Trino, which reads it through the real trino-salesforce
plugin. Both read the same stand-in org (tests/salesforce_double.py) over HTTP. Every object of
the org is listed, its columns offered with their tags, and registered, as the Register Table form
does it; a tag taken off stays off when the server restarts. The embedding model is a stand-in too: an
OpenAI-compatible server giving each text a fixed vector.

Reachability: Trino runs in a container and the stand-in org on the test host, as in
tests/integration/test_code_source_sidecar_trino.py: on Linux it listens on the default bridge's
gateway, and on Docker Desktop on loopback, which the container reaches as
``host.docker.internal``."""

# Requirements: REQ-1946, REQ-2282

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

import httpx
import pytest
import yaml

from tests import salesforce_double
from tests.helpers import registered_id
from tests.integration.test_code_source_sidecar_trino import _container_reach
from tests.salesforce_double import PROSE, RECORDS, SOBJECTS

pytestmark = [pytest.mark.integration]

_SOURCE = "sf-prose"
_DOMAIN = "sales"
_ROLE = "org_admin"
_TAG = "natural_language"
#: How each engine's reader spells a Salesforce name.
_SPELLINGS: dict[str, Callable[[str], str]] = {"duckdb": str, "trino": str.lower}


@dataclass
class Org:
    server: Any
    spell: Callable[[str], str]


#: A question sharing no word with the comment it is about, and the vectors of both; any other
#: text's is ``_ELSE``.
_QUESTION = "missed delivery"
_LATE, _INVOICE = RECORDS["CaseComment"]
_MEANING = {
    _QUESTION: [1.0, 0.0, 0.1],
    _LATE["CommentBody"]: [0.9, 0.1, 0.0],
    _INVOICE["CommentBody"]: [0.0, 1.0, 0.0],
}
_ELSE = [0.0, 0.0, 1.0]


class _Embeddings(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        data = [{"embedding": _MEANING.get(text, _ELSE)} for text in asked["input"]]
        body = json.dumps({"data": data}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base's name
        return None


@contextmanager
def _embedding_model() -> Iterator[str]:
    """The stand-in embedding model served on loopback; yields its base address."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Embeddings)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _config(engine: str, embedding_url: str) -> dict:
    return {
        "vector_models": [
            {"id": "stub-3d", "provider": "openai", "dimensions": 3, "base_url": embedding_url}
        ],
        "federation_engine": engine,
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": _DOMAIN, "description": "Sales"}],
        "roles": [],
        "sources": [],
        "tables": [],
    }


def _ask(srv: Any, query: str) -> dict[str, Any]:
    """An admin call's data. A source whose server is still starting says so and is asked again,
    as the admin's pages ask it again (REQ-1824)."""
    deadline = time.monotonic() + 300
    while True:
        response = httpx.post(
            f"{srv.base_url}/admin/graphql",
            json={"query": query},
            headers={"X-Provisa-Role": _ROLE},
            timeout=srv.request_timeout + 120,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        errors = body.get("errors") or []
        if not errors:
            return body["data"]
        assert all(e["message"].startswith("STARTING:") for e in errors), body
        assert time.monotonic() < deadline, body
        time.sleep(2)


def _do(srv: Any, mutation: str) -> str:
    (result,) = _ask(srv, f"mutation {{ {mutation} {{ success message }} }}").values()
    assert result["success"], result["message"]
    return result["message"]


@pytest.fixture(scope="module", params=sorted(_SPELLINGS))
def org(request, tmp_path_factory) -> Iterator[Org]:
    from provisa.federation import pgwire_replica as pr
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    engine = request.param
    org_id = f"sfprose_{engine}"
    work = tmp_path_factory.mktemp(org_id)
    path = work / "config.yaml"
    reach = _container_reach() if engine == "trino" else {}
    bind = reach.get(pr.BIND_HOST_ENV, "127.0.0.1")
    with salesforce_double.serving(bind) as port, _embedding_model() as embedding_url:
        path.write_text(yaml.safe_dump(_config(engine, embedding_url)))
        srv = IsolatedServer(
            org_id,
            engine=engine,
            config=str(path),
            materialize_store_url=(
                f"duckdb:///{work / 'materialize.duckdb'}" if engine == "duckdb" else None
            ),
        )
        srv.start(timeout=300)
        try:
            mapping = json.dumps(
                {
                    "auth_type": "ACCESS_TOKEN",
                    "access_token": "stand-in",
                    "instance_url": f"http://{reach.get(pr.ENGINE_HOST_ENV, bind)}:{port}",
                }
            )
            _do(
                srv,
                f'createSource(input: {{id: "{_SOURCE}", type: "salesforce", '
                f'host: "https://acme.my.salesforce.com", mappingJson: {json.dumps(mapping)}}})',
            )
            yield Org(srv, _SPELLINGS[engine])
        finally:
            srv.stop_process()
            asyncio.run(drop_org_schema(org_id))


@pytest.fixture(scope="module")
def schema(org: Org) -> str:
    schemas = _ask(org.server, f'{{ availableSchemas(sourceId: "{_SOURCE}") }}')["availableSchemas"]
    assert "sf_prose" in schemas
    return "sf_prose"


def _columns(org: Org, schema: str, table: str) -> list[dict]:
    return _ask(
        org.server,
        f'{{ availableColumnsMetadata(sourceId: "{_SOURCE}", schemaName: "{schema}", '
        f'tableName: "{table}") {{ name dataType suppliedTags }} }}',
    )["availableColumnsMetadata"]


@pytest.fixture(scope="module")
def registered(org: Org, schema: str) -> dict[str, int]:
    """Every object of the org registered with the columns its reader lists: its id by its name."""
    ids = {}
    for table in map(org.spell, SOBJECTS):
        columns = ", ".join(
            f'{{name: "{c["name"]}", dataType: "{c["dataType"]}", visibleTo: ["{_ROLE}"]}}'
            for c in _columns(org, schema, table)
        )
        ids[table] = registered_id(
            _do(
                org.server,
                f'registerTable(input: {{sourceId: "{_SOURCE}", domainId: "{_DOMAIN}", '
                f'schemaName: "{schema}", tableName: "{table}", columns: [{columns}]}})',
            )
        )
    return ids


def _tagged(org: Org) -> set[tuple[int, str]]:
    assignments = _ask(org.server, "{ tagAssignments { tagId tableId columnName } }")
    return {
        (a["tableId"], a["columnName"])
        for a in assignments["tagAssignments"]
        if a["tagId"] == _TAG and a["tableId"] is not None
    }


def test_the_reader_serves_the_orgs_objects_under_the_names_the_list_is_matched_to(org, schema):
    tables = _ask(
        org.server,
        f'{{ availableTables(sourceId: "{_SOURCE}", schemaName: "{schema}") {{ name }} }}',
    )["availableTables"]
    # The pgwire server also serves its two listings of the org, _salesforce_objects and _columns.
    served = {t["name"] for t in tables if not t["name"].startswith("_salesforce_")}
    assert served == {org.spell(sobject) for sobject in SOBJECTS}


@pytest.mark.parametrize("sobject", sorted(SOBJECTS))
def test_the_form_is_offered_each_prose_field_tagged(org, schema, sobject):
    columns = _columns(org, schema, org.spell(sobject))
    assert {c["name"] for c in columns} == {org.spell(f) for f in SOBJECTS[sobject]}
    assert {c["name"]: c["suppliedTags"] for c in columns if c["suppliedTags"]} == {
        org.spell(field): [_TAG] for field in PROSE.get(sobject, ())
    }


def _search(org: Org) -> list[dict]:
    response = httpx.post(
        f"{org.server.base_url}/data/sql",
        json={
            "sql": f"select * from provisa.search_text('{_QUESTION}', 1, '{_DOMAIN}', '')",
            "role": _ROLE,
        },
        headers={"X-Provisa-Role": _ROLE},
        timeout=org.server.request_timeout + 60,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sql"]


def _why_not_searched(org: Org) -> str:
    """The end of the server's log from its last warning of a column not searched: the answer says
    only that a database answered with an error (REQ-2282), and the log what the error was."""
    log = org.server.dump_stderr_debug()
    return log[max(log.rfind("text search: "), 0) :][:6000]


def test_a_comment_is_found_by_meaning_with_no_one_marking_a_key(org, registered):
    tables = _ask(org.server, "{ tables { id columns { columnName isPrimaryKey } } }")["tables"]
    keys = {t["id"]: [c["columnName"] for c in t["columns"] if c["isPrimaryKey"]] for t in tables}
    assert {i: keys[i] for i in registered.values()} == {
        i: [org.spell("Id")] for i in registered.values()
    }
    # Registering started the embedding in the background.
    deadline = time.monotonic() + 180
    while not (
        found := [r for r in _search(org) if r["not_searched"] is None and r["typed"] is None]
    ):
        assert time.monotonic() < deadline, f"{_search(org)}\n{_why_not_searched(org)}"
        time.sleep(2)
    assert [(r["row_key"], r["snippet"]) for r in found] == [(_LATE["Id"], _LATE["CommentBody"])]
    assert found[0]["ranked_by"].startswith("meaning")
    assert not set(_QUESTION.split()) & set(_LATE["CommentBody"].lower().split())


def test_registering_tags_them_and_a_tag_taken_off_stays_off_after_a_restart(org, registered):
    expected = {
        (registered[org.spell(sobject)], org.spell(field))
        for sobject, fields in PROSE.items()
        for field in fields
    }
    assert _tagged(org) == expected
    removed = (registered[org.spell("Case")], org.spell("Subject"))
    _do(
        org.server,
        f'unassignTag(input: {{tagId: "{_TAG}", objectType: "column", tableId: {removed[0]}, '
        f'columnName: "{removed[1]}"}})',
    )
    assert _tagged(org) == expected - {removed}
    org.server.restart()
    assert _tagged(org) == expected - {removed}
