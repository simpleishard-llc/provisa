# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6f1b0e-5a5d-4a44-9d1e-7b3c2f8a6d17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The database name a pgwire client connects to, in a single-tenant deployment (REQ-1235, amended
2026-11-24): the configured name and ``postgres`` are served, any other is refused as PostgreSQL
refuses it. Read off the wire, in each way a connection is admitted."""

from __future__ import annotations

import base64
import socket
import struct
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import provisa.pgwire.server as pgwire
from provisa.auth.models import AuthIdentity
from provisa.pgwire.server import ProvisaConnection, ProvisaServer, stop_pgwire_server

_OK = (b"R", struct.pack("!i", 0))


class _Provider:
    auth_scheme = "basic"

    @property
    def token_validators(self):
        return {"basic": self._validate}

    async def _validate(self, token: str) -> AuthIdentity:
        username, password = base64.b64decode(token).decode().split(":", 1)
        if password != "secret":
            raise ValueError("Invalid credentials")
        return AuthIdentity(
            user_id=username,
            email=None,
            display_name=username,
            roles=["analyst"],
            raw_claims={"sub": username},
        )


def _state(auth_config: dict | None) -> MagicMock:
    state = MagicMock()
    state.contexts = {"analyst": MagicMock(tables={})}
    state.roles = {"analyst": {"id": "analyst", "capabilities": ["query_development"]}}
    state.auth_config = auth_config
    state.auth_middleware_active = auth_config is not None
    state.multitenancy = False
    state.org_id = "root"
    state.admin_db = None
    state.meta_qualifiers = {}
    return state


@pytest.fixture
def port():
    server = ProvisaServer(("127.0.0.1", 0), ProvisaConnection(), ssl_ctx=None)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    stop_pgwire_server(server)


@pytest.fixture(params=["password", "trust"])
def admitted_by(request, monkeypatch) -> str:
    """Each way the main listener admits a connection."""
    password = {"provider": "simple", "default_role": "analyst", "role_mapping": []}
    config = password if request.param == "password" else None
    monkeypatch.setattr(pgwire, "state", _state(config))
    monkeypatch.setattr("provisa.auth.wiring.build_auth_provider", lambda *_a, **_k: _Provider())
    return request.param


def _message(stream) -> tuple[bytes, bytes]:
    kind = stream.read(1)
    (length,) = struct.unpack("!i", stream.read(4))
    return kind, stream.read(length - 4)


def _sign_in(port: int, database: str | None, password: str = "secret") -> tuple[bytes, bytes]:
    """What a sign-in naming ``database`` is answered: AuthenticationOk, or the error."""
    named = b"" if database is None else b"database\x00" + database.encode() + b"\x00"
    startup = struct.pack("!i", 196608) + b"user\x00analyst\x00" + named + b"\x00"
    with socket.create_connection(("127.0.0.1", port), timeout=30) as conn:
        conn.sendall(struct.pack("!i", len(startup) + 4) + startup)
        stream = conn.makefile("rb")
        kind, body = _message(stream)
        if (kind, body) == (b"R", struct.pack("!i", 3)):  # a cleartext password is asked for
            secret = password.encode() + b"\x00"
            conn.sendall(b"p" + struct.pack("!i", len(secret) + 4) + secret)
            kind, body = _message(stream)
        return kind, body


def _fields(error: bytes) -> dict[str, str]:
    return {f[:1].decode(): f[1:].decode() for f in error.split(b"\x00") if f}


@pytest.mark.parametrize("database", ["nosuchdb", "analyst", "Provisa", "root"])
def test_any_other_name_is_refused_as_postgresql_refuses_it(port, admitted_by, database):
    kind, body = _sign_in(port, database)
    assert kind == b"E"
    assert _fields(body) == {
        "S": "FATAL",
        "V": "FATAL",
        "C": "3D000",
        "M": f'database "{database}" does not exist',
    }


@pytest.mark.parametrize("database", ["provisa", "postgres"])
def test_the_configured_name_and_postgres_are_served(port, admitted_by, database):
    assert _sign_in(port, database) == _OK


@pytest.mark.parametrize("database", [None, ""])
def test_a_connection_naming_no_database_is_served(port, admitted_by, database):
    assert _sign_in(port, database) == _OK


def test_a_wrong_password_is_answered_before_the_database_name(port, monkeypatch):
    """PostgreSQL authenticates first: who cannot sign in is told nothing of the databases."""
    config = {"provider": "simple", "default_role": "analyst", "role_mapping": []}
    monkeypatch.setattr(pgwire, "state", _state(config))
    monkeypatch.setattr("provisa.auth.wiring.build_auth_provider", lambda *_a, **_k: _Provider())
    kind, body = _sign_in(port, "nosuchdb", password="wrong")
    assert (kind, _fields(body)["C"]) == (b"E", "28P01")


def test_under_multitenancy_the_name_is_an_orgs():
    """There the database name names the org, which its own resolver admits or refuses."""
    pgwire.admit_database(SimpleNamespace(multitenancy=True), {"database": "acme"})
