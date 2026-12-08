# Copyright (c) 2026 Kenneth Stott
# Canary: a7b8c9d0-e1f2-3456-0123-678901234567
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Phase 1 wire protocol integration tests.

Spins up a ProvisaServer on a random port (no TLS, no full app stack),
connects with asyncpg, and verifies the PG wire protocol handshake,
SELECT 1, catalog queries, and auth rejection.

The auth provider is stubbed so no real bcrypt/DB is needed.
"""

from __future__ import annotations

import asyncio
import socket
import struct
import threading
import time
from unittest.mock import MagicMock, patch

import asyncpg
import pytest
import pytest_asyncio

from provisa.executor.result import QueryResult as EngineResult
from provisa.pgwire.server import ProvisaConnection, ProvisaServer


def _free_port() -> int:
    from provisa.core.port_lease import lease_port

    return lease_port()


def _make_server(port: int) -> ProvisaServer:
    conn = ProvisaConnection()
    server = ProvisaServer(("127.0.0.1", port), conn, ssl_ctx=None)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    time.sleep(0.1)
    return server


def _stub_auth_provider(valid_user: str, valid_password: str):
    """A provider accepting one username/password pair through the ``basic`` presentation.

    pgwire hands the startup credential to the provider's scheme validator, so a stub has to
    offer one — the username and password arrive base64-encoded as ``user:password``.
    """
    import base64

    from provisa.auth.models import AuthIdentity

    class _Stub:
        auth_scheme = "basic"

        @property
        def token_validators(self):
            return {"basic": self._validate_basic}

        async def _validate_basic(self, token: str) -> AuthIdentity:
            username, password = base64.b64decode(token).decode().split(":", 1)
            if username != valid_user or password != valid_password:
                raise ValueError("Invalid credentials")
            return AuthIdentity(
                user_id=username,
                email=None,
                display_name=username,
                roles=[username],
                raw_claims={"sub": username},
            )

    return _Stub()


@pytest_asyncio.fixture(scope="module")
async def pgwire_server():
    port = _free_port()
    server = _make_server(port)
    yield port
    server.shutdown()


@pytest.fixture(scope="module")
def mock_state():
    ctx = MagicMock()
    ctx.tables = {}
    state = MagicMock()
    state.contexts = {"alice": ctx}
    state.schema_build_cache = {"column_types": {}}
    state.auth_config = {"provider": "simple", "default_role": "alice", "role_mapping": []}
    state.auth_middleware_active = True
    state.multitenancy = False
    state.admin_db = None  # no control plane: no debug-trace settings to read (REQ-1910)
    return state


@pytest.mark.asyncio
async def test_select_1(pgwire_server, mock_state):
    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")

    async def _stub_pipeline(
        sql, role_id, params=None, wire_formats=None, *, deliver, as_of=None, parsed=None
    ):
        return EngineResult(rows=[(1,)], column_names=["?column?"])

    async def _stub_describe(sql, role_id, *, as_of=None, parsed=None):
        from provisa.pgwire._pipeline import _Described

        return _Described([("?column?", "INT")], None)

    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
        patch("provisa.pgwire._pipeline.govern_pgwire_plan", _stub_pipeline),
        patch("provisa.pgwire._pipeline.describe_pgwire_statement", _stub_describe),
    ):
        conn = await asyncpg.connect(
            host="127.0.0.1",
            port=port,
            user="alice",
            password="secret",
            database="provisa",
        )
        result = await conn.fetchval("SELECT 1")
        await conn.close()
    assert result == 1


@pytest.mark.asyncio
async def test_wrong_password_raises(pgwire_server, mock_state):
    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")
    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
    ):
        with pytest.raises(asyncpg.InvalidPasswordError):
            await asyncpg.connect(
                host="127.0.0.1",
                port=port,
                user="alice",
                password="wrong",
                database="provisa",
            )


@pytest.mark.asyncio
async def test_none_provider_trust_mode(pgwire_server):
    """provider=none: any username accepted, password ignored, username becomes role_id."""
    port = pgwire_server
    trust_state = MagicMock()
    ctx = MagicMock()
    ctx.tables = {}
    trust_state.contexts = {"analyst": ctx}
    trust_state.schema_build_cache = {"column_types": {}}
    trust_state.auth_config = {"provider": "none"}
    trust_state.auth_middleware_active = False

    async def _stub_pipeline(
        sql, role_id, params=None, wire_formats=None, *, deliver, as_of=None, parsed=None
    ):
        from provisa.executor.result import QueryResult as EngineResult

        return EngineResult(rows=[(role_id,)], column_names=["role"])

    async def _stub_describe(sql, role_id, *, as_of=None, parsed=None):
        from provisa.pgwire._pipeline import _Described

        return _Described([("role", "VARCHAR")], None)

    with (
        patch("provisa.api.app.state", trust_state),
        patch("provisa.pgwire._pipeline.govern_pgwire_plan", _stub_pipeline),
        patch("provisa.pgwire._pipeline.describe_pgwire_statement", _stub_describe),
    ):
        conn = await asyncpg.connect(
            host="127.0.0.1",
            port=port,
            user="analyst",
            password="ignored",
            database="provisa",
        )
        row = await conn.fetchrow("SELECT 1")
        await conn.close()
    assert row is not None


def test_trust_mode_asks_no_password(pgwire_server):
    """provider=none answers the startup with AuthenticationOk, as PostgreSQL trust does: libpq
    with no password -- a data-quality checker scanning through pgwire -- connects, where a
    password request would fail it client-side ("fe_sendauth: no password supplied")."""
    import psycopg

    trust_state = MagicMock()
    trust_state.contexts = {}
    trust_state.auth_config = {"provider": "none"}
    trust_state.auth_middleware_active = False
    with patch("provisa.api.app.state", trust_state):
        conn = psycopg.connect(
            host="127.0.0.1", port=pgwire_server, user="analyst", dbname="provisa", password=""
        )
        try:
            assert conn.info.status == psycopg.pq.ConnStatus.OK
        finally:
            conn.close()


@pytest.mark.asyncio
async def test_show_server_version(pgwire_server, mock_state):
    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")
    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
    ):
        conn = await asyncpg.connect(
            host="127.0.0.1",
            port=port,
            user="alice",
            password="secret",
            database="provisa",
        )
        row = await conn.fetchrow("SHOW server_version")
        await conn.close()
    assert row is not None
    assert "provisa" in str(row[0])


@pytest.mark.asyncio
async def test_catalog_pg_namespace(pgwire_server, mock_state):
    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")
    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
    ):
        conn = await asyncpg.connect(
            host="127.0.0.1",
            port=port,
            user="alice",
            password="secret",
            database="provisa",
        )
        rows = await conn.fetch("SELECT nspname FROM pg_catalog.pg_namespace")
        await conn.close()
    ns_names = [r["nspname"] for r in rows]
    assert "public" in ns_names
    assert "pg_catalog" in ns_names


@pytest.mark.asyncio
async def test_set_does_not_raise(pgwire_server, mock_state):
    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")
    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
    ):
        conn = await asyncpg.connect(
            host="127.0.0.1",
            port=port,
            user="alice",
            password="secret",
            database="provisa",
        )
        status = await conn.execute("SET search_path TO public")
        await conn.close()
    assert status == "SET"


@pytest.mark.asyncio
async def test_multi_statement(pgwire_server, mock_state):
    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")
    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
    ):
        conn = await asyncpg.connect(
            host="127.0.0.1",
            port=port,
            user="alice",
            password="secret",
            database="provisa",
        )
        status = await conn.execute("BEGIN; COMMIT")
        await conn.close()
    assert status == "COMMIT"


@pytest.mark.asyncio
async def test_a_simple_query_of_transaction_control_then_a_catalog_select(
    pgwire_server, mock_state
):
    """DuckDB's postgres extension opens its catalog scan with ONE simple-Query message holding a
    transaction-control statement and a catalog SELECT. Each statement is answered in turn — the
    BEGIN with no rows, the SELECT with the catalog's — and the message completes."""
    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")
    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
    ):
        conn = await asyncpg.connect(
            host="127.0.0.1", port=port, user="alice", password="secret", database="provisa"
        )
        try:
            status = await conn.execute(
                "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;\n\n"
                "SELECT oid, nspname\nFROM pg_namespace\n\nORDER BY oid;"
            )
            # The connection is usable afterwards: the message ended in ReadyForQuery.
            names = [r["nspname"] for r in await conn.fetch("SELECT nspname FROM pg_namespace")]
        finally:
            await conn.close()
    # The last statement's own completion tag: the catalog SELECT returned its rows.
    assert status.startswith("SELECT ") and int(status.split()[1]) >= 1
    assert "pg_catalog" in names


_BEGIN_THEN_SELECT = b"BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT 1 AS a;"


def _read_messages(sock: socket.socket, pending: bytearray) -> list[tuple[bytes, bytes]]:
    """Backend messages off ``sock`` up to and including the next ReadyForQuery ('Z') or
    AuthenticationCleartextPassword request: (type byte, body)."""
    messages: list[tuple[bytes, bytes]] = []
    while True:
        while len(pending) >= 5:
            size = struct.unpack("!i", pending[1:5])[0]
            if len(pending) < 1 + size:
                break
            kind, body = bytes(pending[:1]), bytes(pending[5 : 1 + size])
            del pending[: 1 + size]
            messages.append((kind, body))
            if kind == b"Z" or (kind == b"R" and body[:4] == struct.pack("!i", 3)):
                return messages
        chunk = sock.recv(65536)
        assert chunk, f"server closed the connection after {messages!r}"
        pending.extend(chunk)


def _simple_query_messages(port: int, query: bytes) -> list[tuple[bytes, bytes]]:
    """The backend messages one simple-Query message is answered with, through its ReadyForQuery:
    on a thread of its own, as the server answers on the test's loop."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=30)
    pending = bytearray()
    try:
        startup = b"user\x00alice\x00database\x00provisa\x00\x00"
        sock.sendall(struct.pack("!ii", 8 + len(startup), 196608) + startup)
        if _read_messages(sock, pending)[-1][0] == b"R":  # cleartext password asked for
            password = b"secret\x00"
            sock.sendall(b"p" + struct.pack("!i", 4 + len(password)) + password)
            assert _read_messages(sock, pending)[-1] == (b"Z", b"I")
        sock.sendall(b"Q" + struct.pack("!i", 5 + len(query)) + query + b"\x00")
        return _read_messages(sock, pending)
    finally:
        sock.close()


@pytest.mark.asyncio
async def test_a_simple_query_answers_begin_and_then_its_select(pgwire_server, mock_state):
    """REQ-883: one simple-Query message of a BEGIN and a SELECT answers each statement in order:
    the BEGIN (a transaction no-op) with its CommandComplete, then the SELECT with its
    RowDescription, DataRow and CommandComplete: every message read, not only the last tag."""
    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")
    governed: list[str] = []

    async def _stub_pipeline(
        sql, role_id, params=None, wire_formats=None, *, deliver, as_of=None, parsed=None
    ):
        governed.append(sql)
        return EngineResult(rows=[(1,)], column_names=["a"])

    async def _stub_describe(sql, role_id, *, as_of=None, parsed=None):
        from provisa.pgwire._pipeline import _Described

        return _Described([("a", "INT")], None)

    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
        patch("provisa.pgwire._pipeline.govern_pgwire_plan", _stub_pipeline),
        patch("provisa.pgwire._pipeline.describe_pgwire_statement", _stub_describe),
    ):
        messages = await asyncio.to_thread(_simple_query_messages, port, _BEGIN_THEN_SELECT)

    assert [kind for kind, _ in messages] == [b"C", b"T", b"D", b"C", b"Z"], messages
    assert messages[0][1] == b"BEGIN\x00"
    row_description = messages[1][1]
    assert struct.unpack("!h", row_description[:2]) == (1,)  # one column ...
    assert row_description[2:4] == b"a\x00"  # ... named a
    assert messages[2][1] == struct.pack("!hi", 1, 1) + b"1"  # one row: a = 1
    assert messages[3][1] == b"SELECT 1\x00"
    assert messages[4][1] == b"T"  # the BEGIN left the session in a transaction block
    # The BEGIN is answered by the transaction intercept, never governed as a query.
    assert [s.strip().rstrip(";") for s in governed] == ["SELECT 1 AS a"]


@pytest.mark.asyncio
async def test_a_sessions_time_travel_applies_to_every_statement_it_runs(pgwire_server, mock_state):
    """REQ-2110: SET provisa.as_of / provisa.as_recorded on a session is the time travel every
    statement it runs is governed under, as the HTTP transports' headers are; RESET clears it and
    a value that cannot be read is refused by name."""
    from provisa.mv.bitemporal import request_as_of

    port = pgwire_server
    provider = _stub_auth_provider("alice", "secret")
    governed_under: list[str | None] = []

    async def _stub_pipeline(
        sql, role_id, params=None, wire_formats=None, *, deliver, as_of=None, parsed=None
    ):
        governed_under.append(as_of)
        return EngineResult(rows=[(1,)], column_names=["?column?"])

    async def _stub_describe(sql, role_id, *, as_of=None, parsed=None):
        from provisa.pgwire._pipeline import _Described

        return _Described([("?column?", "INT")], None)

    with (
        patch("provisa.auth.wiring.build_auth_provider", return_value=provider),
        patch("provisa.api.app.state", mock_state),
        patch("provisa.pgwire._pipeline.govern_pgwire_plan", _stub_pipeline),
        patch("provisa.pgwire._pipeline.describe_pgwire_statement", _stub_describe),
    ):
        conn = await asyncpg.connect(
            host="127.0.0.1", port=port, user="alice", password="secret", database="provisa"
        )
        try:
            await conn.fetchval("SELECT 1")
            await conn.execute("SET provisa.as_recorded = '2026-10-03T18:00:00'")
            await conn.fetchval("SELECT 1")
            await conn.execute("SET provisa.as_of TO '2026-10-03'")
            await conn.fetchval("SELECT 1")
            await conn.fetchval("SELECT 1")
            await conn.execute("RESET provisa.as_recorded")
            await conn.execute("SET provisa.as_of = DEFAULT")
            await conn.fetchval("SELECT 1")
            with pytest.raises(asyncpg.PostgresError, match="provisa.as_recorded"):
                await conn.execute("SET provisa.as_recorded = 'yesterday'")
        finally:
            await conn.close()
    recorded = request_as_of(None, "2026-10-03T18:00:00")
    both = request_as_of("2026-10-03", "2026-10-03T18:00:00")
    assert governed_under == [None, recorded, both, both, None]
