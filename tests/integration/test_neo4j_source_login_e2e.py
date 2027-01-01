# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6f4d7e-52c1-4f0a-9c3e-7d18a2e65b94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Neo4j that asks for a login is read with the one its source holds, however the source was
saved (REQ-295): declared in the configuration, created and edited through the admin API as the
Sources form does, or registered on the REST router.

A Neo4j of this module's own requires its login; the lane's shared one requires none, and a source
with no login still reads it. The configuration's login is an ``${env:...}`` reference and the
form's a ``${secret:...}`` one, resolved at each call and stored as written. A wrong password is
refused in words that name the source and nothing of the login.

The login goes only where the form says: over https when HTTPS is ticked, and to the address last
saved, for the tables already registered too."""

# Requirements: REQ-295, REQ-1668, REQ-1670, REQ-1695

from __future__ import annotations

import json
import os
import ssl
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
import yaml

from provisa.core.db import init_schema
from tests.workflow_log import masked

pytestmark = [pytest.mark.integration, pytest.mark.requires_neo4j]

_REPO = Path(__file__).parents[2]
_SCHEMA_SQL = (_REPO / "provisa" / "core" / "schema.sql").read_text()
_ROLE = "org_admin"
_ORG = "neo4j_login_e2e"
_USER = "neo4j"
_PASSWORD = masked(f"graph-{uuid.uuid4().hex}")
_VAULTED = "${secret:graph_login}"
_WRONG = f"other-{uuid.uuid4().hex}"
_LABEL = "LoginAdopter"
_SEED = [(1, "Sara Kim"), (2, "Tom Evans"), (3, "Amy Zhao")]
_ROWS = [{"adopter_id": i, "name": n} for i, n in _SEED]
_CYPHER = (
    f"MATCH (a:{_LABEL}) RETURN a.adopter_id AS adopter_id, a.name AS name ORDER BY a.adopter_id"
)
_READY_S = 240


def _seed(port: int, auth: tuple[str, str] | None) -> None:
    create = " ".join(f"CREATE (:{_LABEL} {{adopter_id: {i}, name: '{n}'}})" for i, n in _SEED)
    for stmt in (f"MATCH (a:{_LABEL}) DETACH DELETE a", create):
        resp = httpx.post(
            f"http://localhost:{port}/db/neo4j/tx/commit",
            json={"statements": [{"statement": stmt}]},
            auth=auth,
            timeout=60,
        )
        assert resp.status_code == 200 and resp.json()["errors"] == [], resp.text


@pytest.fixture(scope="module")
def login_port() -> Iterator[int]:
    """The HTTP port of a Neo4j that requires ``_USER``'s login, seeded."""
    compose = yaml.safe_load((_REPO / "docker-compose.test.yml").read_text())
    name = f"provisa-neo4j-login-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::7474"]
        + ["-e", f"NEO4J_AUTH={_USER}/{_PASSWORD}"]
        # The wrong passwords sent here do not lock the user the other tests read as.
        + ["-e", "NEO4J_dbms_security_auth__max__failed__attempts=0"]
        + [compose["services"]["neo4j"]["image"]],
        check=True,
        capture_output=True,
    )
    try:
        mapped = subprocess.run(
            ["docker", "port", name, "7474/tcp"], check=True, capture_output=True, text=True
        ).stdout.split(":")[-1]
        port = int(mapped)
        deadline = time.monotonic() + _READY_S
        while True:
            try:
                _seed(port, (_USER, _PASSWORD))
                break
            except (httpx.HTTPError, AssertionError):
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
        yield port
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)


@pytest.fixture(scope="module")
def open_port() -> int:
    """The HTTP port of the lane's Neo4j, which requires no login, seeded."""
    port = int(os.environ["NEO4J_HTTP_PORT"])
    _seed(port, None)
    return port


@contextmanager
def _listening(answer: Callable[[bytes, str | None], bytes], tls: ssl.SSLContext | None = None):
    """An HTTP listener on this host answering each POST with ``answer(body, authorization)``: its
    port, and the Authorization header of every request that reached it."""
    seen: list[str | None] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- the base class's name
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(self.headers.get("Authorization"))
            said = answer(body, self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(said)))
            self.end_headers()
            self.wfile.write(said)

    listener = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    if tls is not None:
        listener.socket = tls.wrap_socket(listener.socket, server_side=True)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    try:
        yield listener.server_address[1], seen
    finally:
        listener.shutdown()
        listener.server_close()


_OLD_ROWS = [{"adopter_id": 9, "name": "Old Address"}]


def _old_answer(_body: bytes, _login: str | None) -> bytes:
    """What a Neo4j holding one other row answers."""
    row = {"columns": ["adopter_id", "name"], "data": [{"row": [9, "Old Address"]}]}
    return json.dumps({"results": [row], "errors": []}).encode()


@pytest.fixture(scope="module")
def certificate(tmp_path_factory) -> tuple[Path, Path]:
    """A certificate for ``localhost`` and its key; the server under test trusts it."""
    where = tmp_path_factory.mktemp("neo4j_tls")
    cert, key = where / "cert.pem", where / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"]
        + ["-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"]
        + ["-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )
    return cert, key


@pytest.fixture(scope="module")
def https_port(login_port, certificate) -> Iterator[int]:
    """The Neo4j that requires a login, reached over HTTPS."""

    def _forward(body: bytes, login: str | None) -> bytes:
        headers = {"Content-Type": "application/json"}
        if login is not None:
            headers["Authorization"] = login
        return httpx.post(
            f"http://localhost:{login_port}/db/neo4j/tx/commit",
            content=body,
            headers=headers,
            timeout=60,
        ).content

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(*certificate)
    with _listening(_forward, tls) as (port, _seen):
        yield port


#: Read live through its built-in code on every query (REQ-2491): asked for, and no landing TTL.
_LIVE = {"federation_hints": {"reach": "scan"}, "cache_ttl": 0}


def _source(source_id: str, port: int, **given: object) -> dict:
    return {
        "id": source_id,
        "type": "neo4j",
        "host": "localhost",
        "port": port,
        "database": "neo4j",
        "cache_ttl": 300,
        **given,
    }


def _table(source_id: str, table: str) -> dict:
    return {
        "source_id": source_id,
        "domain_id": "graph",
        "schema": "neo4j",
        "table": table,
        "query_template": _CYPHER,
        "columns": [
            {"name": "adopter_id", "data_type": "integer", "visible_to": [_ROLE]},
            {"name": "name", "data_type": "varchar", "visible_to": [_ROLE]},
        ],
    }


@pytest.fixture(scope="module")
def server(login_port, open_port, certificate, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    base = yaml.safe_load((_REPO / "tests/fixtures/sample_config.yaml").read_text())
    user = "${env:NEO4J_LOGIN_IT_USER}"
    cfg = {
        "naming": base["naming"],
        "roles": base["roles"],
        "relationships": [],
        "sources": [
            _source(
                "cfg-graph", login_port, username=user, password="${env:NEO4J_LOGIN_IT_PASSWORD}"
            ),
            _source("wrong-graph", login_port, username=user, password="${env:NEO4J_LOGIN_IT_BAD}"),
            _source("open-graph", open_port),
            _source(
                "live-graph",
                login_port,
                username=user,
                password="${env:NEO4J_LOGIN_IT_PASSWORD}",
                **_LIVE,
            ),
            _source(
                "wrong-live-graph",
                login_port,
                username=user,
                password="${env:NEO4J_LOGIN_IT_BAD}",
                **_LIVE,
            ),
        ],
        "domains": [{"id": "graph", "description": "neo4j login e2e"}],
        "tables": [
            _table("cfg-graph", "cfg_adopter"),
            _table("wrong-graph", "wrong_adopter"),
            _table("open-graph", "open_adopter"),
            _table("live-graph", "live_adopter"),
            _table("wrong-live-graph", "wrong_live_adopter"),
        ],
    }
    path = tmp_path_factory.mktemp("neo4j_login") / "config.yaml"
    path.write_text(yaml.safe_dump(cfg))
    srv = IsolatedServer(
        _ORG,
        engine="duckdb",
        config=str(path),
        control_plane="own",
        env={
            "NEO4J_LOGIN_IT_USER": _USER,
            "NEO4J_LOGIN_IT_PASSWORD": _PASSWORD,
            "NEO4J_LOGIN_IT_BAD": _WRONG,
            "SSL_CERT_FILE": str(certificate[0]),
        },
    )
    srv.start(timeout=240)
    try:
        _secret(srv, "graph_login", _PASSWORD)
        yield srv
    finally:
        srv.stop_process()


def _call(srv, method: str, path: str, body: dict) -> httpx.Response:
    return httpx.request(
        method,
        f"{srv.base_url}{path}",
        json=body,
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 30,
    )


def _sql(srv, table: str) -> httpx.Response:
    return _call(
        srv,
        "POST",
        "/data/sql",
        {"sql": f"SELECT adopter_id, name FROM graph.{table} ORDER BY adopter_id"},
    )


def _gql(srv, query: str) -> dict:
    resp = _call(srv, "POST", "/admin/graphql", {"query": query})
    assert resp.status_code == 200 and "errors" not in resp.json(), resp.text
    (answer,) = resp.json()["data"].values()
    return answer


def _saved(srv, mutation: str) -> None:
    result = _gql(srv, f"mutation {{ {mutation} {{ success message }} }}")
    assert result["success"], result


def _preview(srv, source_id: str) -> dict:
    return _gql(
        srv,
        f'query {{ neo4jPreview(sourceId: "{source_id}", cypher: {json.dumps(_CYPHER)}) '
        "{ rows columns { name dataType } error } }",
    )


def _secret(srv, name: str, value: str) -> None:
    resp = _call(srv, "PUT", f"/admin/orgs/{srv.org_id}/secrets/{name}", {"value": value})
    assert resp.status_code == 200, resp.text


def _form(
    source_id: str, port: int, password: str, *, https: bool = False, live: bool = False
) -> str:
    held = {**({"use_https": "true"} if https else {}), **({"reach": "scan"} if live else {})}
    hints = json.dumps(json.dumps(held)) if held else "null"
    ttl = 0 if live else 300
    return (
        f'input: {{ id: "{source_id}", type: "neo4j", host: "localhost", port: {port}, '
        f'database: "neo4j", username: "{_USER}", password: "{password}", cacheTtl: {ttl}, '
        f"federationHintsJson: {hints} }}"
    )


def _assert_login_refused(text: str, source_id: str) -> None:
    assert f"Neo4j refused the login of source '{source_id}'" in text, text
    assert _WRONG not in text and _PASSWORD not in text, text
    assert "localhost" not in text and "developer.mozilla.org" not in text, text


def test_a_source_the_configuration_declares_is_read_with_its_login(server):
    resp = _sql(server, "cfg_adopter")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["sql"] == _ROWS
    previewed = _preview(server, "cfg-graph")
    assert previewed["error"] is None, previewed
    assert previewed["rows"] == _ROWS


def test_a_source_with_no_login_still_reads(server):
    resp = _sql(server, "open_adopter")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["sql"] == _ROWS
    previewed = _preview(server, "open-graph")
    assert previewed["error"] is None, previewed
    assert previewed["rows"] == _ROWS


def test_a_wrong_password_is_refused_in_plain_words(server):
    previewed = _preview(server, "wrong-graph")
    assert previewed["rows"] == []
    _assert_login_refused(previewed["error"], "wrong-graph")
    resp = _sql(server, "wrong_adopter")
    assert resp.status_code >= 400, resp.text
    _assert_login_refused(resp.json()["detail"], "wrong-graph")


def test_a_source_the_form_saves_is_read_with_its_login_as_last_edited(server, login_port):
    """Created with a wrong password and told so, then edited to the right one: both are
    references to secrets of the organisation's vault, which only a bound vault resolves."""
    _secret(server, "graph_wrong", _WRONG)
    _secret(server, "graph_right", _PASSWORD)
    _saved(server, f"createSource({_form('form-graph', login_port, '${secret:graph_wrong}')})")
    _assert_login_refused(_preview(server, "form-graph")["error"], "form-graph")

    _saved(server, f"updateSource({_form('form-graph', login_port, '${secret:graph_right}')})")
    previewed = _preview(server, "form-graph")
    assert previewed["error"] is None, previewed
    assert previewed["rows"] == _ROWS

    columns = ", ".join(
        f'{{ name: "{c["name"]}", dataType: "{c["dataType"]}", visibleTo: ["{_ROLE}"] }}'
        for c in previewed["columns"]
    )
    _saved(
        server,
        'registerTable(input: { sourceId: "form-graph", domainId: "graph", schemaName: "neo4j", '
        f'tableName: "form_adopter", queryTemplate: {json.dumps(_CYPHER)}, '
        f"columns: [{columns}] }})",
    )
    resp = _sql(server, "form_adopter")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["sql"] == _ROWS


def _register(srv, source_id: str, table: str) -> None:
    columns = ", ".join(
        f'{{ name: "{name}", dataType: "{kind}", visibleTo: ["{_ROLE}"] }}'
        for name, kind in (("adopter_id", "integer"), ("name", "text"))
    )
    _saved(
        srv,
        f'registerTable(input: {{ sourceId: "{source_id}", domainId: "graph", schemaName: "neo4j", '
        f'tableName: "{table}", queryTemplate: {json.dumps(_CYPHER)}, columns: [{columns}] }})',
    )


def test_an_edit_moves_the_tables_already_registered(server, login_port, https_port):
    """No table is registered again: the next read goes to the address just saved, and the login
    no longer to the old one; ticking HTTPS is such an edit."""
    with _listening(_old_answer) as (old_port, seen):
        _saved(server, f"createSource({_form('moved-graph', old_port, _VAULTED)})")
        _register(server, "moved-graph", "moved_adopter")
        resp = _sql(server, "moved_adopter")
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["sql"] == _OLD_ROWS
        assert seen
        for port, https in ((login_port, False), (https_port, True)):
            _saved(server, f"updateSource({_form('moved-graph', port, _VAULTED, https=https)})")
            seen.clear()
            resp = _sql(server, "moved_adopter")
            assert resp.status_code == 200, resp.text
            assert resp.json()["data"]["sql"] == _ROWS
            assert seen == []


def _fetched_by_the_api_client(srv, table: str) -> int:
    """How many reads of ``table`` the server's Python API client made (its copy path's line)."""
    return srv.dump_stderr_debug().count(f"[MAT] REST fallback for {table}:")


@contextmanager
def _added(port: int):
    """One more adopter in the Neo4j that requires a login; removed at the end."""

    def _run(statement: str) -> None:
        resp = httpx.post(
            f"http://localhost:{port}/db/neo4j/tx/commit",
            json={"statements": [{"statement": statement}]},
            auth=(_USER, _PASSWORD),
            timeout=60,
        )
        assert resp.status_code == 200 and resp.json()["errors"] == [], resp.text

    _run(f"CREATE (:{_LABEL} {{adopter_id: 4, name: 'Late Comer'}})")
    try:
        yield {"adopter_id": 4, "name": "Late Comer"}
    finally:
        _run(f"MATCH (a:{_LABEL} {{adopter_id: 4}}) DELETE a")


def _assert_read_live(srv, table: str, port: int) -> None:
    """``table`` answers what its Neo4j holds now, read by its built-in code."""
    resp = _sql(srv, table)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["sql"] == _ROWS
    with _added(port) as added:
        resp = _sql(srv, table)
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["sql"] == [*_ROWS, added]
    assert _fetched_by_the_api_client(srv, table) == 0


def test_a_source_read_live_is_read_with_its_login(server, login_port):
    """REQ-2491: the built-in code reads with the login the source holds, as the copy does."""
    _assert_read_live(server, "live_adopter", login_port)


def _assert_live_read_refused(srv, table: str) -> None:
    """``table``'s live read is refused, told as the engine's error of any source it reads in place
    is (REQ-2087, test_source_errors_told): by its condition, no word of the source's repeated."""
    resp = _sql(srv, table)
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == "Failed to prepare COPY: the source refused the statement"


def test_a_wrong_password_of_a_source_read_live_is_refused(server):
    """The read is refused; the source's preview says it is the login, in plain words."""
    _assert_live_read_refused(server, "wrong_live_adopter")
    _assert_login_refused(_preview(server, "wrong-live-graph")["error"], "wrong-live-graph")


def test_a_source_the_form_saves_live_is_read_with_its_login_as_last_edited(server, login_port):
    """The login is the only thing the edit changes: the table registered before it is read with
    the new one."""
    _secret(server, "live_wrong", _WRONG)
    _secret(server, "live_right", _PASSWORD)
    wrong = _form("live-form", login_port, "${secret:live_wrong}", live=True)
    _saved(server, f"createSource({wrong})")
    _register(server, "live-form", "live_form_adopter")
    _assert_live_read_refused(server, "live_form_adopter")
    right = _form("live-form", login_port, "${secret:live_right}", live=True)
    _saved(server, f"updateSource({right})")
    _assert_read_live(server, "live_form_adopter", login_port)


def test_a_source_with_https_ticked_is_read_over_https(server, https_port):
    _saved(server, f"createSource({_form('tls-graph', https_port, _VAULTED, https=True)})")
    previewed = _preview(server, "tls-graph")
    assert previewed["error"] is None, previewed
    assert previewed["rows"] == _ROWS
    _register(server, "tls-graph", "tls_adopter")
    resp = _sql(server, "tls_adopter")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["sql"] == _ROWS


def test_no_login_is_sent_to_a_http_address_with_https_ticked(server):
    with _listening(_old_answer) as (port, seen):
        _saved(server, f"createSource({_form('plain-graph', port, _VAULTED, https=True)})")
        assert _preview(server, "plain-graph")["error"]
        _register(server, "plain-graph", "plain_adopter")
        assert _sql(server, "plain_adopter").status_code >= 400
        assert seen == []


def test_no_answer_or_log_of_the_server_holds_the_password(server):
    sources = _call(
        server, "POST", "/admin/graphql", {"query": "query { sources { id username passwordRef } }"}
    )
    assert sources.status_code == 200 and "cfg-graph" in sources.text, sources.text
    logged = Path(server._stderr_file.name).read_text(errors="replace")  # noqa: SLF001
    for value in (_PASSWORD, _WRONG):
        assert value not in sources.text
        assert value not in logged


_ROUTER_SOURCE = "neo4j_login_router_it"


@pytest_asyncio.fixture(loop_scope="session")
async def router_plane(tenant_db, platform_admin_db, monkeypatch):
    """The org's model store the REST router writes to, laid out."""
    from provisa.api import org_runtime
    from provisa.api.admin import neo4j_router
    from provisa.api.app import state

    async def _uncounted(*_args) -> None:
        """No model is in force in this process, so no move is counted against one."""

    await init_schema(tenant_db, _SCHEMA_SQL)
    model_db = tenant_db.laying_out("org_default")
    monkeypatch.setattr(state, "model_db", model_db)
    monkeypatch.setattr(state, "api_sources", {})
    monkeypatch.setattr(org_runtime, "count_source_moves", _uncounted)
    monkeypatch.setattr(neo4j_router, "require_capability_request", lambda _r, _c: None)
    monkeypatch.setenv("NEO4J_LOGIN_IT_PASSWORD", _PASSWORD)
    monkeypatch.setenv("NEO4J_LOGIN_IT_BAD", _WRONG)
    yield model_db
    async with model_db.acquire() as conn:
        await conn.execute(f"DELETE FROM api_sources WHERE id = '{_ROUTER_SOURCE}'")


async def _registered_rows(plane, port: int, **login: str) -> list[tuple]:
    """Register the source on the router, load it as a restart does, and read a table of it."""
    from provisa.api.admin import neo4j_router
    from provisa.api_source.loader import load_api_sources
    from provisa.api_source.models import ApiColumn, ApiColumnType
    from provisa.events.source_loader import make_openapi_loader
    from provisa.neo4j.source import Neo4jSourceConfig, build_endpoint

    body = neo4j_router.Neo4jSourceRequest(
        source_id=_ROUTER_SOURCE, host="localhost", port=port, **login
    )
    answer = await neo4j_router.register_neo4j_source(body, SimpleNamespace())  # type: ignore[arg-type]
    assert _PASSWORD not in repr(answer)
    async with plane.acquire() as conn:
        _, sources = await load_api_sources(conn, {})
    endpoint = build_endpoint(
        Neo4jSourceConfig(source_id=_ROUTER_SOURCE, host="localhost", port=port),
        "router_adopter",
        _CYPHER,
        [
            ApiColumn(name="adopter_id", type=ApiColumnType.integer),
            ApiColumn(name="name", type=ApiColumnType.string),
        ],
    )
    fetch = make_openapi_loader(
        SimpleNamespace(
            api_endpoints={(_ROUTER_SOURCE, "router_adopter"): endpoint}, api_sources=sources
        )
    )
    rows = await fetch(
        SimpleNamespace(id=_ROUTER_SOURCE), SimpleNamespace(table_name="router_adopter")
    )
    return [(r["adopter_id"], r["name"]) for r in rows]


@pytest.mark.asyncio(loop_scope="session")
async def test_a_source_the_router_registers_is_read_with_its_login(
    router_plane, login_port, open_port
):
    right = {"username": _USER, "password": "${env:NEO4J_LOGIN_IT_PASSWORD}"}
    assert await _registered_rows(router_plane, login_port, **right) == _SEED
    with pytest.raises(Exception, match="Neo4j refused the login of source") as refused:
        await _registered_rows(
            router_plane, login_port, username=_USER, password="${env:NEO4J_LOGIN_IT_BAD}"
        )
    _assert_login_refused(str(refused.value), _ROUTER_SOURCE)
    # Registered again with none, it keeps none: the Neo4j that asks for one is told apart.
    assert await _registered_rows(router_plane, open_port) == _SEED
    with pytest.raises(Exception, match="asks for a login"):
        await _registered_rows(router_plane, login_port)
