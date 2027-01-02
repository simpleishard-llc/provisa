# Copyright (c) 2026 Kenneth Stott
# Canary: 47df02dd-9b7f-4536-8dd6-00d87af4d11f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The export to a Neo4j server asks query_development, as the graph page it is made from does, and
tells a refusal in its own words: the server's status, and Neo4j's own messages (REQ-719) alone.
"""

# Requirements: REQ-713, REQ-718, REQ-719, REQ-2006

from __future__ import annotations

import json
import socketserver
import threading
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import insert, select

from provisa.api.org_runtime import runtime_key
from provisa.core.schema_admin import user_org_memberships
from provisa.core.schema_org import roles as roles_table
from provisa.core.schema_org import user_role_assignments
from provisa.security.inheritance import flatten_role_dicts
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    _PASSWORD,
    ORG,
    deployment,
)
from tests.unit.test_platform_rights_deployment_org import HOME, both  # noqa: F401 -- the fixture

_WORDS = "words-of-the-other-server"
_TAKEN = json.dumps({"results": [], "errors": []})

_DRAWN = {
    "nodes": [{"id": 1, "label": "N", "tableLabel": "N", "properties": {"a": "b"}}],
    "edges": [],
}
_BODIES = {
    "drawn": _DRAWN,
    "query": {"read": "query", "query": "MATCH (n) RETURN n"},
    "session": {"read": "session"},
}


def _http(status: str, body: str) -> bytes:
    return (
        f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}"
    ).encode()


@pytest.fixture
def listener():
    """A server on this machine that answers each request with ``says``; ``seen`` counts them."""
    held = SimpleNamespace(says=_http("200 OK", _TAKEN), seen=0, url="")

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            size = 0
            while (line := self.rfile.readline()).strip():
                if line.lower().startswith(b"content-length:"):
                    size = int(line.split(b":")[1])
            self.rfile.read(size)
            held.seen += 1
            self.wfile.write(held.says)

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        held.url = f"http://127.0.0.1:{server.server_address[1]}"
        yield held
        server.shutdown()


@pytest.fixture
async def export(both, control_plane, listener, monkeypatch):  # noqa: F811
    """Exports to ``listener`` as a caller: lee holds ``usage`` alone in the deployment's own
    organization and kit ``query_development`` in both; None presents no credential."""
    from provisa.api.app import state
    from provisa.api.rest import graph_tools_router
    from provisa.gql.label_map import CypherLabelMap

    async with both.platform.acquire() as conn:
        await conn.execute_core(insert(user_org_memberships).values(user_id="lee", org_id=HOME))
    stores = {HOME: control_plane.org(), ORG: both.stores["prod"]}
    held = {HOME: {"bare": ("usage", "lee"), "dev": ("query_development", "kit")}}
    held[ORG] = {"dev": ("query_development", "kit")}
    empty = CypherLabelMap(nodes={}, relationships={})
    monkeypatch.setattr(graph_tools_router, "_build_label_map", lambda *_a: empty)
    for org, store in stores.items():
        async with store.acquire() as conn:
            for role, (right, who) in held[org].items():
                await conn.execute_core(
                    insert(roles_table).values(
                        id=role, description="t", capabilities=[right], domain_access=["*"]
                    )
                )
                await conn.execute_core(
                    insert(user_role_assignments).values(user_id=who, role_id=role, domain_id="*")
                )
            rows = (await conn.execute_core(select(roles_table))).fetchall()
        runtime: Any = state.org_registry.get(runtime_key(org, "prod"))
        runtime.roles = {r["id"]: r for r in flatten_role_dicts([dict(r._mapping) for r in rows])}
        runtime.tenant_db = runtime.model_db
        runtime.role_build_inputs = {
            "tables": [],
            "rls_rules": [],
            "metrics": [],
            "withdrawn_tables": [],
        }
        runtime.contexts = {r: object() for r in (*runtime.roles, "public")}

    async def asked(who: str | None, body: dict = _DRAWN, *, org: str = HOME) -> httpx.Response:
        role = {None: None, "lee": "bare", "kit": "dev"}[who]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=both.app, raise_app_exceptions=False),
            base_url=f"http://{org}.provisa.org",
            timeout=60,
        ) as client:
            return await client.post(
                "/data/neo4j-export",
                json={**body, "url": listener.url, "username": "u", "password": "p"},
                headers={} if role is None else {"X-Provisa-Role": role},
                auth=None if who is None else (who, _PASSWORD),
            )

    return asked


@pytest.mark.parametrize("kind", _BODIES)
@pytest.mark.parametrize(
    ("who", "status", "code"),
    [(None, 401, "auth.authentication_required"), ("lee", 403, "auth.missing_capability")],
    ids=["visitor", "usage_only"],
)
async def test_an_export_asks_the_right(export, listener, who, status, code, kind):
    answer = await export(who, _BODIES[kind])
    assert listener.seen == 0
    assert (answer.status_code, answer.json()["code"]) == (status, code), answer.text


async def test_a_holder_of_the_right_exports_to_a_server_of_its_own_network(export, listener):
    answer = await export("kit")
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"imported": 1, "errors": [], "kept_as_text": []}
    assert listener.seen > 0


async def test_an_org_held_to_public_addresses_still_is(export, listener, monkeypatch):
    monkeypatch.setattr("provisa.security.sandbox_egress.held", lambda org: org == ORG)
    answer = await export("kit", org=ORG)
    assert answer.json()["code"] == "egress.private_destination", answer.text
    assert listener.seen == 0


@pytest.mark.parametrize(
    ("says", "status", "code"),
    [
        (_http("404 Not Found", _WORDS), 404, "cypher.neo4j_refused"),
        (_http("200 OK", _WORDS), 502, "cypher.neo4j_refused"),
        (_http("200 OK", json.dumps([_WORDS])), 502, "cypher.neo4j_refused"),
        (_http("200 OK", json.dumps({"data": _WORDS})), 502, "cypher.neo4j_refused"),
        (_http("200 OK", json.dumps({"errors": [_WORDS]})), 502, "cypher.neo4j_refused"),
        (
            _http("200 OK", json.dumps({"errors": [{"code": "E1", "message": _WORDS}]})),
            502,
            "cypher.neo4j_refused",
        ),
        (f"{_WORDS}\r\n\r\n".encode(), 502, "cypher.neo4j_unreachable"),
    ],
    ids=["status", "text", "list", "no_errors", "bare_error", "other_error", "no_http"],
)
async def test_an_answer_that_is_not_neo4js_is_not_repeated(export, listener, says, status, code):
    listener.says = says
    answer = await export("kit")
    assert listener.seen > 0
    assert _WORDS not in answer.text
    assert (answer.status_code, answer.json()["code"]) == (status, code), answer.text


async def test_a_message_of_neo4js_own_is_said(export, listener):
    error = {"code": "Neo.ClientError.Schema.ConstraintValidationFailed", "message": _WORDS}
    listener.says = _http("200 OK", json.dumps({"results": [], "errors": [error]}))
    answer = await export("kit")
    assert answer.status_code == 200, answer.text
    assert answer.json()["errors"] == [_WORDS]


@pytest.mark.parametrize("commit", [None, _WORDS], ids=["absent", "other"])
async def test_a_transaction_begun_nowhere_is_refused_in_its_own_words(listener, caplog, commit):
    from provisa.api.rest.graph_tools_router import Neo4jServer, _Commit, send_whole
    from provisa.api.rest.neo4j_statements import ExportedNode, ModelTypes, statements

    began = {"errors": []} if commit is None else {"errors": [], "commit": commit}
    listener.says = _http("201 Created", json.dumps(began))
    node = ExportedNode(id=1, label="N", tableLabel="N", properties={})
    answer = await send_whole(
        Neo4jServer(url=listener.url, username="u", password="p"),
        statements([node], [], ModelTypes(), many=True),
        _Commit(),
    )
    said = json.loads(bytes(answer.body))
    assert (answer.status_code, said["code"]) == (502, "cypher.neo4j_refused")
    assert _WORDS not in json.dumps(said) + caplog.text
