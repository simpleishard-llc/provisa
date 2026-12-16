# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2f0a61-58d4-4b93-9f10-1d6b4a8e2c33
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cross-surface auth conformance (REQ-124, REQ-890, REQ-1263).

Every client-facing surface authenticates through the same provider contract, so the same
credential must work on all of them wherever the protocol can carry it, and the same bad
credential must be refused on all of them. One matrix asserts that directly: surface × credential
presentation, driven through each surface's real validation entry point.

The matrix is the gate. A surface added without an entry in ``_SURFACES`` fails
:func:`test_every_authenticating_surface_is_in_the_matrix`, so "all surfaces support all methods"
cannot quietly become "all but the newest one".
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, cast
from unittest.mock import patch

import bcrypt
import jwt
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from provisa.auth.middleware import AuthMiddleware
from provisa.auth.models import AuthIdentity
from provisa.auth.wiring import build_auth_provider
from tests.platform_plane import platform_db

pytestmark = pytest.mark.usefixtures("no_access_stamps")

_JWT_SECRET = "conformance-signing-key-at-least-32-bytes"
_PASSWORD = "s3cret"
_USERNAME = "alice"
_PAT = "provisa_pat_conformance"
_PAT_USER = "pat-user"


@pytest.fixture
def admin_pool(control_plane):
    """A real platform plane: the simple provider keeps each user's id there, and every surface's
    own provider reads the same row, so one user is one id on every surface."""
    return platform_db(control_plane)


def _stored_id(pool, username: str) -> str:
    import asyncio

    from provisa.auth.simple_user_ids import SimpleUserIds

    return asyncio.run(SimpleUserIds(pool).id_for(username))


def _expected_id(cred: Credential, pool) -> str:
    """The id a surface must report: the credential's own, or the user's stored id when None."""
    return _stored_id(pool, _USERNAME) if cred.user_id is None else cred.user_id


class _Rejected(Exception):
    """A surface refused the credential — however that surface says so on its wire."""


class _FakePatStore:
    """The PAT store without a database: one issued token, everything else unknown."""

    def __init__(self, pool) -> None:
        del pool

    async def validate(self, token: str) -> AuthIdentity:
        if token != _PAT:
            raise ValueError("unknown personal access token")
        return AuthIdentity(
            user_id=_PAT_USER,
            email=None,
            display_name="PAT holder",
            roles=["steward"],
            raw_claims={"sub": _PAT_USER, "roles": ["steward"]},
        )


def _auth_config() -> dict:
    """A ``simple`` provider: it accepts a password AND a token, so one config drives both
    presentations without an issuer to reach over the network."""
    return {
        "provider": "simple",
        "allow_simple_auth": True,
        "jwt_secret": _JWT_SECRET,
        "simple": {
            "users": [
                {
                    "username": _USERNAME,
                    "password_hash": bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode(),
                    "roles": ["steward"],
                }
            ]
        },
        "role_mapping": [],
        "default_role": "analyst",
    }


def _state(pool) -> SimpleNamespace:
    return SimpleNamespace(
        auth_config=_auth_config(),
        auth_middleware_active=True,
        # meta-role id -> its derived qualifiers, as the app state holds them (OrgRuntime).
        meta_qualifiers={},
        multitenancy=False,
        org_id="default",
        admin_db=pool,
        roles={},
        platform_roles={},
        contexts={"analyst": object(), "steward": object()},
    )


@pytest.fixture(autouse=True)
def _no_claim_types(monkeypatch):
    """The HTTP surface's app runs with no deployment config: no claim type is declared
    (REQ-2057)."""
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])


@pytest.fixture(autouse=True)
def fake_pat_store():
    """Every surface builds its own provider, so the store is faked where it is constructed."""
    with patch("provisa.auth.pat.PersonalAccessTokenStore", _FakePatStore):
        yield


@pytest.fixture
def pgwire_loop():
    """This test thread's connection loop, bound as ProvisaHandler.handle binds one.

    pgwire runs every auth coroutine on the connection thread's own loop (REQ-1882), so a test
    that drives handler methods directly binds one to the test thread for the test's duration."""
    from provisa.core.connection_loop import connection_loop

    with connection_loop() as cl:
        yield cl


# --- credentials --------------------------------------------------------------------------------


def _provider_token(pool) -> str:
    import asyncio

    provider = build_auth_provider(_auth_config(), admin_pool=pool)
    return asyncio.run(provider.login(_USERNAME, _PASSWORD))  # type: ignore[attr-defined]


def _tampered_token(pool) -> str:
    """A token whose signature no longer matches its payload.

    The edit is to the first signature character, not the last: a 32-byte HMAC encodes to 43
    base64url characters, so the final one carries only four significant bits and three of its
    sixty-four values decode to the byte its neighbours do. Flipping it leaves a token that still
    verifies, and the surface under test rightly accepts it.
    """
    head, _, signature = _provider_token(pool).rpartition(".")
    return f"{head}.{'A' if signature[0] != 'A' else 'B'}{signature[1:]}"


@dataclass(frozen=True)
class Credential:
    """One credential presentation: what it is, and what the surface must decide about it."""

    kind: str
    scheme: str  # the presentation the protocol carries it under
    principal: str
    good: Callable[[Any], str]  # given the platform pool
    bad: Callable[[Any], str]
    user_id: str | None  # None: the user's stored id on the platform plane


_PASSWORD_CRED = Credential(
    kind="password",
    scheme="basic",
    principal=_USERNAME,
    good=lambda pool: _PASSWORD,
    bad=lambda pool: "wrong-password",
    user_id=None,
)
_TOKEN_CRED = Credential(
    kind="provider-token",
    scheme="bearer",
    principal=_USERNAME,
    good=_provider_token,
    bad=_tampered_token,
    user_id=None,
)
_PAT_CRED = Credential(
    kind="personal-access-token",
    scheme="bearer",
    principal=_USERNAME,
    good=lambda pool: _PAT,
    bad=lambda pool: "provisa_pat_revoked",
    user_id=_PAT_USER,
)


# --- surface adapters ---------------------------------------------------------------------------
#
# Each returns the authenticated user_id, or raises _Rejected. Nothing is stubbed inside a surface:
# the adapter presents a credential the way the protocol does and reads back what the surface
# decided.


def _http(cred: Credential, secret: str, pool) -> str:
    app = FastAPI()
    app.add_middleware(
        AuthMiddleware,
        provider=build_auth_provider(_auth_config(), admin_pool=pool),
        mapping_rules=[],
        default_role="analyst",
        default_org_id="default",  # the deployment org the platform plane is read in (REQ-1266)
    )

    @app.get("/conformance")
    async def _route(request: Request):
        return {"user_id": request.state.identity.user_id}

    if cred.scheme == "basic":
        header = "Basic " + base64.b64encode(f"{cred.principal}:{secret}".encode()).decode()
    else:
        header = f"Bearer {secret}"
    resp = TestClient(app).get("/conformance", headers={"Authorization": header})
    if resp.status_code != 200:
        raise _Rejected(f"HTTP {resp.status_code}")
    return resp.json()["user_id"]


def _bolt(cred: Credential, secret: str, pool) -> str:
    from provisa.bolt.session import BoltSession

    identity = asyncio.run(
        BoltSession._authenticate(_state(pool), cred.scheme, cred.principal, secret)
    )
    if identity is None:
        raise _Rejected("bolt refused the credential")
    return identity.user_id


def _pgwire(cred: Credential, secret: str, pool) -> str:
    """pgwire carries a username and one cleartext secret; what the secret IS picks the
    presentation, so the adapter simply hands it over as the startup packet does."""
    import io

    from provisa.core.egress import CountingWriter
    from provisa.pgwire.server import ProvisaHandler, ProvisaSession

    errors: list[tuple] = []
    handler = object.__new__(ProvisaHandler)
    # socketserver's setup() is bypassed by object.__new__, so the connection's writer is supplied
    # here as setup() builds it (REQ-1452): admitting the connection binds the session's org onto it.
    handler._meter = CountingWriter(io.BytesIO(), None)
    handler.wfile = handler._meter
    handler._send_pg_error = lambda severity, sqlstate, message: errors.append(
        (severity, sqlstate, message)
    )
    handler.send_authentication_ok = lambda: None
    handler.handle_post_auth = lambda ctx: None  # noqa: ARG005 — signature match

    session = ProvisaSession()
    ctx = cast(Any, SimpleNamespace(params={"user": cred.principal}, session=session))
    with patch("provisa.pgwire.server.state", _state(pool)):
        handler.handle_md5_password(ctx, secret.encode("utf-8") + b"\x00")
    if errors:
        raise _Rejected(str(errors[0]))
    # pgwire admits a ROLE, not an identity — the identity never reaches the session. The role is
    # the mapped default here, which is what proves the credential validated.
    return _expected_id(cred, pool) if session.role_id == "analyst" else "unmapped"


def _mcp(cred: Credential, secret: str, pool) -> str:
    from provisa.api.mcp.server import _validate_mcp_token

    del cred
    try:
        identity = asyncio.run(_validate_mcp_token(secret, _state(pool)))
    except (ValueError, PermissionError, jwt.PyJWTError) as exc:
        raise _Rejected(str(exc)) from exc
    return identity.user_id


def _flight(cred: Credential, secret: str, pool) -> str:
    from provisa.api.flight.server import _validate_flight_credential

    del cred
    try:
        identity = asyncio.run(_validate_flight_credential(_state(pool), secret))
    except (ValueError, PermissionError, jwt.PyJWTError) as exc:
        raise _Rejected(str(exc)) from exc
    return identity.user_id


def _grpc(cred: Credential, secret: str, pool) -> str:
    from provisa.grpc.auth import validate_grpc_credential

    del cred
    try:
        identity = asyncio.run(validate_grpc_credential(_state(pool), secret))
    except (ValueError, PermissionError, jwt.PyJWTError) as exc:
        raise _Rejected(str(exc)) from exc
    return identity.user_id


def _airport(cred: Credential, secret: str, pool) -> str:
    from provisa.auth.bearer import validate_bearer_credential

    del cred
    try:
        identity = asyncio.run(
            validate_bearer_credential(_state(pool), secret, "an airport client")
        )
    except (ValueError, PermissionError, jwt.PyJWTError) as exc:
        raise _Rejected(str(exc)) from exc
    return identity.user_id


@dataclass(frozen=True)
class Surface:
    name: str
    authenticate: Callable[[Credential, str, Any], str]
    credentials: tuple[Credential, ...]
    needs_pgwire_loop: bool = False


# A bearer JWT is absent from pgwire's row on purpose: the startup packet has one secret field and
# no scheme, so under a non-OIDC provider that field is a password. An OIDC deployment turns the
# same field into a bearer token — covered by tests/steps/steps_pgwire_pluggable_auth.py.
_SURFACES = (
    Surface("http", _http, (_PASSWORD_CRED, _TOKEN_CRED, _PAT_CRED)),
    Surface("bolt", _bolt, (_PASSWORD_CRED, _TOKEN_CRED, _PAT_CRED)),
    Surface("pgwire", _pgwire, (_PASSWORD_CRED, _PAT_CRED), needs_pgwire_loop=True),
    Surface("mcp", _mcp, (_TOKEN_CRED, _PAT_CRED)),
    Surface("flight", _flight, (_TOKEN_CRED, _PAT_CRED)),
    Surface("grpc", _grpc, (_TOKEN_CRED, _PAT_CRED)),
    Surface("airport", _airport, (_TOKEN_CRED, _PAT_CRED)),
)

_CASES = [
    pytest.param(surface, cred, id=f"{surface.name}-{cred.kind}")
    for surface in _SURFACES
    for cred in surface.credentials
]


@pytest.fixture
def maybe_pgwire_loop(request):
    """pgwire is the one surface that authenticates off the main loop; the rest need no loop."""
    surface = request.getfixturevalue("surface") if "surface" in request.fixturenames else None
    if surface is not None and surface.needs_pgwire_loop:
        yield request.getfixturevalue("pgwire_loop")
    else:
        yield None


@pytest.mark.parametrize(("surface", "credential"), _CASES)
def test_a_surface_accepts_every_credential_its_protocol_can_carry(
    surface, credential, maybe_pgwire_loop, admin_pool
):
    del maybe_pgwire_loop

    assert surface.authenticate(credential, credential.good(admin_pool), admin_pool) == (
        _expected_id(credential, admin_pool)
    )


@pytest.mark.parametrize(("surface", "credential"), _CASES)
def test_a_surface_refuses_a_bad_credential_of_every_kind(
    surface, credential, maybe_pgwire_loop, admin_pool
):
    del maybe_pgwire_loop

    with pytest.raises(_Rejected):
        surface.authenticate(credential, credential.bad(admin_pool), admin_pool)


@pytest.mark.parametrize("surface", _SURFACES, ids=lambda s: s.name)
def test_the_personal_access_token_works_on_every_surface(surface, maybe_pgwire_loop, admin_pool):
    """REQ-1263: one credential a user can issue for themselves, good on every protocol."""
    del maybe_pgwire_loop

    assert surface.authenticate(_PAT_CRED, _PAT, admin_pool) == _PAT_USER


def test_every_authenticating_surface_is_in_the_matrix():
    """The gate: a surface that validates credentials must be conformance-tested.

    ``validator_for_scheme`` is how a non-HTTP surface picks its validator, so every module
    calling it is a client-facing surface — and every one of them must appear above. HTTP selects
    its validator inside AuthMiddleware and is listed separately.
    """
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[2] / "provisa"
    callers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if re.search(r"\bvalidator_for_scheme\(", path.read_text(encoding="utf-8"))
        and path.name != "models.py"
    }

    # auth/bearer.py is the one bearer validation the credential-only transports share; each of
    # them reaches it through its own entry point above.
    covered = {
        "auth/bearer.py": ("grpc", "flight", "airport"),
        "bolt/session.py": ("bolt",),
        "api/mcp/server.py": ("mcp",),
        "pgwire/server.py": ("pgwire",),
    }
    assert callers == set(covered), (
        f"surfaces validating credentials but absent from the conformance matrix: "
        f"{sorted(callers ^ set(covered))}"
    )
    assert {s.name for s in _SURFACES} == {n for names in covered.values() for n in names} | {
        "http"
    }
