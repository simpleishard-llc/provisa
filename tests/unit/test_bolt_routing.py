# Copyright (c) 2026 Kenneth Stott
# Canary: 6ac8d1cd-6324-4964-8678-a110a9627f92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A driver connects with neo4j:// as it does with bolt:// (REQ-802): ROUTE answers this server as
router, reader and writer, at the address the client connected to.

The official Neo4j Python driver against a real listener, plain, over TLS and through another
port, and a raw client on each Bolt version Provisa speaks, on a socket and over WebSocket. Only
the execution of a statement is stood in for: it answers the role it ran as."""

# Requirements: REQ-802, REQ-807

from __future__ import annotations

import contextlib
import datetime
import ipaddress
import socket
import ssl
import struct
import threading
from typing import Any

import pytest

import provisa.bolt.messages as msg
from provisa.bolt import session as bolt_session
from provisa.bolt.packstream import pack_message, unpack_fields
from provisa.bolt.server import start_bolt_server
from provisa.core import settings_registry
from tests.role_state import RoleState
from tests.unit.test_bolt_show_databases import _held_in_memory

_AUTH = ("analyst", "")


@pytest.fixture
def state(monkeypatch):
    """An unsecured single-org deployment with two roles, whose statements answer their role."""
    import provisa.api.app as appmod
    from provisa.compiler.sql_types import CompilationContext

    held = RoleState(
        auth_config=None,
        multitenancy=False,
        org_id="default",
        config=None,
        roles={"analyst": {}, "auditor": {}},
        contexts={r: CompilationContext(role_id=r) for r in ("analyst", "auditor")},
    )
    monkeypatch.setattr(appmod, "state", held)
    bound = _held_in_memory()
    monkeypatch.setattr(
        bolt_session.BoltSession,
        "_graph_session",
        lambda _self, app_state, *, writes: bound(app_state, writes=writes),
    )

    async def execute(_cypher, _parameters, role_id, **_options):
        return ["role"], [[role_id]], None

    monkeypatch.setattr(bolt_session, "_execute_cypher", execute)
    return held


@contextlib.contextmanager
def _listening(ssl_ctx: ssl.SSLContext | None = None):
    listener = start_bolt_server("127.0.0.1", 0, ssl_ctx)
    try:
        yield listener.port
    finally:
        listener.close()


@pytest.fixture
def port(state):
    with _listening() as bound:
        yield bound


def _pump(source: socket.socket, sink: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while data := source.recv(65536):
            sink.sendall(data)
    with contextlib.suppress(OSError):
        sink.shutdown(socket.SHUT_WR)


@contextlib.contextmanager
def _forwarded(target: int):
    """Another port that reaches ``target``, as a proxy's or a container's mapped port does. Gives
    that port and the count of connections made through it."""
    front = socket.create_server(("127.0.0.1", 0))
    seen: list[int] = []

    def accept() -> None:
        while True:
            try:
                client, _ = front.accept()
            except OSError:
                return
            seen.append(1)
            server = socket.create_connection(("127.0.0.1", target))
            for ends in ((client, server), (server, client)):
                threading.Thread(target=_pump, args=ends, daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    try:
        yield front.getsockname()[1], seen
    finally:
        # Wakes accept() where close() alone does not.
        with contextlib.suppress(OSError):
            front.shutdown(socket.SHUT_RDWR)
        front.close()


def _answers(uri: str, **config: Any) -> None:
    """Every way the driver runs a statement answers at ``uri``, in the home database and a named
    one."""
    from neo4j import GraphDatabase

    with GraphDatabase.driver(uri, auth=_AUTH, **config) as driver:
        driver.verify_connectivity()
        with driver.session() as session:
            assert session.run("RETURN 1").single(strict=True)["role"] == "analyst"
            for run in (session.execute_read, session.execute_write):
                assert run(lambda tx: tx.run("RETURN 1").single(strict=True)["role"]) == "analyst"
        assert driver.execute_query("RETURN 1").records[0]["role"] == "analyst"
        with driver.session(database="provisa_auditor") as session:
            assert session.run("RETURN 1").single(strict=True)["role"] == "auditor"
            read = session.execute_read(lambda tx: tx.run("RETURN 1").single(strict=True)["role"])
            assert read == "auditor"
        named = driver.execute_query("RETURN 1", database_="provisa_auditor", routing_="r")
        assert named.records[0]["role"] == "auditor"


@pytest.mark.parametrize("scheme", ["bolt", "neo4j"])
def test_the_driver_connects_with_either_scheme(port, scheme):
    _answers(f"{scheme}://127.0.0.1:{port}")


def test_the_driver_connects_by_name(port):
    _answers(f"neo4j://localhost:{port}")


def test_a_connection_through_another_port_stays_on_it(port):
    """The listener's own port is not one the client could reach: every connection of the driver's
    is made through the port it was given."""
    from neo4j import GraphDatabase

    with _forwarded(port) as (mapped, seen):
        _answers(f"neo4j://127.0.0.1:{port}")
        assert seen == []
        _answers(f"neo4j://127.0.0.1:{mapped}")
        assert seen
        with GraphDatabase.driver(f"neo4j://127.0.0.1:{mapped}", auth=_AUTH) as driver:
            served = driver.execute_query("RETURN 1").summary.server.address
        assert served == ("127.0.0.1", mapped)


@pytest.fixture(scope="module")
def tls(tmp_path_factory) -> ssl.SSLContext:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    where = tmp_path_factory.mktemp("tls") / "pair.pem"
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "provisa-test")])
    now = datetime.datetime.now(datetime.UTC)
    address = x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([address]), False)
        .sign(key, hashes.SHA256())
    )
    where.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
        + cert.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(where)
    context.trusted = str(where)  # type: ignore[attr-defined]  # what a client of it trusts
    return context


def test_the_driver_connects_over_tls(state, tls):
    """neo4j+ssc:// takes any certificate; neo4j+s:// is the same connection with the certificate
    verified, against the CAs the driver is given here."""
    from neo4j import TrustCustomCAs

    with _listening(tls) as bound:
        _answers(f"neo4j+ssc://127.0.0.1:{bound}")
        _answers(
            f"neo4j://127.0.0.1:{bound}",
            encrypted=True,
            trusted_certificates=TrustCustomCAs(tls.trusted),  # type: ignore[attr-defined]
        )


# -- Each version, on each transport ----------------------------------------------------------


class _Client:
    """A Bolt client of one version, over a socket or WebSocket."""

    def __init__(self, port: int, version: tuple[int, int], transport: str) -> None:
        self._buffer = b""
        if transport == "websocket":
            import websocket

            ws = websocket.create_connection(
                f"ws://127.0.0.1:{port}", timeout=10, suppress_origin=True
            )
            self._send, self._receive, self.close = ws.send_binary, ws.recv, ws.close
        else:
            sock = socket.create_connection(("127.0.0.1", port), timeout=10)
            self._send, self.close = sock.sendall, sock.close
            self._receive = lambda: sock.recv(65536)
        self._send(msg.MAGIC + msg.encode_version(*version) + b"\x00" * 12)
        assert self._read(4) == msg.encode_version(*version)
        self._version = version

    def _read(self, n: int) -> bytes:
        while len(self._buffer) < n:
            data = self._receive()
            assert data, "the server closed the connection"
            self._buffer += data
        taken, self._buffer = self._buffer[:n], self._buffer[n:]
        return taken

    def ask(self, tag: int, *fields: Any) -> tuple[int, dict]:
        message = pack_message(tag, *fields)
        self._send(struct.pack("!H", len(message)) + message + b"\x00\x00")
        answer = b""
        while size := struct.unpack("!H", self._read(2))[0]:
            answer += self._read(size)
        return answer[1], unpack_fields(answer[2:])[0] if answer[0] & 0x0F else {}

    def sign_in(self, routing: dict | None) -> None:
        credentials = {"scheme": "basic", "principal": "analyst", "credentials": ""}
        hello: dict[str, Any] = {"user_agent": "test/1"}
        if routing is not None:
            hello["routing"] = routing
        if self._version[0] < 5:
            assert self.ask(msg.HELLO, {**hello, **credentials})[0] == msg.SUCCESS
        else:
            assert self.ask(msg.HELLO, hello)[0] == msg.SUCCESS
            assert self.ask(msg.LOGON, credentials)[0] == msg.SUCCESS


def _table(address: str, **database: str) -> dict:
    return {
        "rt": {
            "ttl": 300,
            "servers": [{"addresses": [address], "role": r} for r in ("ROUTE", "READ", "WRITE")],
            **database,
        }
    }


@contextlib.contextmanager
def _signed_in(port, routing, version=(5, 4), transport="socket"):
    client = _Client(port, version, transport)
    try:
        client.sign_in(routing)
        yield client
    finally:
        client.close()


@pytest.mark.parametrize("transport", ["socket", "websocket"])
@pytest.mark.parametrize("version", msg.SUPPORTED_VERSIONS, ids=lambda v: f"{v[0]}.{v[1]}")
def test_every_version_answers_the_clients_address(port, version, transport):
    with _signed_in(port, {"address": "graph.example:7000"}, version, transport) as client:
        # Named in ROUTE; and in HELLO alone.
        asked = client.ask(msg.ROUTE, {"address": "graph.example:7001"}, [], {"db": "provisa_x"})
        assert asked == (msg.SUCCESS, _table("graph.example:7001", db="provisa_x"))
        asked = client.ask(msg.ROUTE, {}, [], {})
        assert asked == (msg.SUCCESS, _table("graph.example:7000", db="neo4j"))


def test_the_address_is_the_connections_whoever_signs_in_on_it(port):
    """A driver signs another user in with LOGOFF and LOGON, sending no second HELLO."""
    with _signed_in(port, {"address": "graph.example:7000"}) as client:
        assert client.ask(msg.LOGOFF)[0] == msg.SUCCESS
        other = {"scheme": "basic", "principal": "auditor", "credentials": ""}
        assert client.ask(msg.LOGON, other)[0] == msg.SUCCESS
        asked = client.ask(msg.ROUTE, {}, [], {})
        assert asked == (msg.SUCCESS, _table("graph.example:7000", db="neo4j"))


def test_a_multi_tenant_home_database_is_left_unnamed(port, state):
    """There ``neo4j`` names no org and a RUN naming it is refused (REQ-1235); a driver told no
    name goes on naming none, as it does on bolt://."""
    with _signed_in(port, None) as client:
        state.multitenancy = True
        asked = client.ask(msg.ROUTE, {"address": "acme.example:7687"}, [], {})
        assert asked == (msg.SUCCESS, _table("acme.example:7687"))


def test_a_client_naming_no_address_is_given_the_configured_one(port, monkeypatch):
    monkeypatch.setenv("PROVISA_HOSTNAME", "provisa.example")
    monkeypatch.setenv("PROVISA_BOLT_PORT", "7688")
    with _signed_in(port, None) as client:
        asked = client.ask(msg.ROUTE, {}, [], {})
        assert asked == (msg.SUCCESS, _table("provisa.example:7688", db="neo4j"))


def test_with_no_address_at_all_the_setting_is_named(port, monkeypatch):
    monkeypatch.delenv("PROVISA_HOSTNAME", raising=False)
    assert settings_registry.resolve("server.hostname").source == "default"
    with _signed_in(port, None) as client:
        tag, told = client.ask(msg.ROUTE, {}, [], {})
        assert tag == msg.FAILURE
        assert told["code"] == "Neo.ClientError.Request.Invalid"
        assert "server.hostname" in told["message"]
        # Failed, as after any failure: what follows is ignored until RESET.
        assert client.ask(msg.ROUTE, {"address": "a:1"}, [], {})[0] == msg.IGNORED
        assert client.ask(msg.RESET)[0] == msg.SUCCESS
        assert client.ask(msg.ROUTE, {"address": "a:1"}, [], {})[0] == msg.SUCCESS
