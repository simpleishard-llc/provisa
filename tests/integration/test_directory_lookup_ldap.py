# Copyright (c) 2026 Kenneth Stott
# Canary: 7be0a9a4-52c8-4f43-8d0b-91d3f6c02440
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A validated token's subject has its groups read from a real LDAP directory (REQ-2440).

The directory is the ``openldap`` service of the isolated test stack; the people and groups are the
``token-people`` and ``token-groups`` of tests/fixtures/ldap/directory.ldif: alice is in
fraud-analysts and in one entitlement list's group, erin in a group no rule maps, named like a role
of the deployment's. The identity provider is a double that signs tokens carrying the subject alone;
the token check, the directory connection and the auth middleware run for real.
"""

# Requirements: REQ-2440

from __future__ import annotations

import os
import socket
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from ldap3 import MODIFY_ADD, MODIFY_DELETE, Connection, Server

from provisa.auth import directory_lookup
from provisa.auth.middleware import AuthMiddleware
from provisa.auth.models import DIRECTORY_NOT_ASKED
from provisa.auth.wiring import build_auth_provider
from provisa.entitlements.lists import parse_idp_entitlements
from tests.jwks_double import IdentityProvider

pytestmark = [pytest.mark.integration, pytest.mark.requires_ldap]

_BASE = "dc=provisa,dc=test"
_ADMIN_DN = f"cn=admin,{_BASE}"
_ADMIN_PASSWORD = "admin-password"
_FRAUD = f"cn=fraud-analysts,ou=token-groups,{_BASE}"
_ALICE = f"uid=alice,ou=token-people,{_BASE}"
_ERIN = f"uid=erin,ou=token-people,{_BASE}"
_MAPPING = [
    {"type": "contains", "claim": "groups", "value": "fraud-analysts", "role": "analyst"},
]


def _server_url() -> str:
    return f"ldap://localhost:{os.environ['LDAP_PORT']}"


def _auth_config(**ldap) -> dict:
    return {
        "provider": "oidc",
        "oidc": {
            "discovery_url": "https://idp.test/.well-known/openid-configuration",
            "client_id": "provisa",
        },
        "directory": {
            "ldap": {
                "server_url": _server_url(),
                "bind_dn": _ADMIN_DN,
                "bind_password": _ADMIN_PASSWORD,
                "user_base_dn": f"ou=token-people,{_BASE}",
                "user_filter": "(uid={username})",
                "group_base_dn": f"ou=token-groups,{_BASE}",
                "group_filter": "(member={user_dn})",
                "group_name_attribute": "cn",
                **ldap,
            },
        },
        "role_mapping": _MAPPING,
        "default_role": "visitor",
    }


@pytest.fixture(autouse=True)
def _fresh_lookups(monkeypatch):
    directory_lookup.lookup_for.cache_clear()
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])
    yield
    directory_lookup.lookup_for.cache_clear()


@pytest.fixture
def clock(monkeypatch):
    """The monotonic clock the lookup reads, moved by the test."""
    now = [1000.0]
    monkeypatch.setattr(
        directory_lookup, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0])
    )
    return now


@pytest.fixture
def idp(monkeypatch):
    from provisa.auth.providers import oauth

    document = {"issuer": "https://idp.test", "jwks_uri": "https://idp.test/jwks"}
    monkeypatch.setattr(oauth.OAuthProvider, "_discovery", lambda _self: document)
    return IdentityProvider(monkeypatch, issuer="https://idp.test", audience="provisa")


@pytest.fixture
def admin():
    conn = Connection(Server(_server_url()), user=_ADMIN_DN, password=_ADMIN_PASSWORD)
    assert conn.bind(), conn.result
    yield conn
    conn.unbind()


async def _asks(idp, subject: str, config: dict | None = None) -> httpx.Response:
    """One HTTP request under a token that carries ``subject`` alone."""
    config = config or _auth_config()
    app = FastAPI()
    app.add_middleware(
        AuthMiddleware,
        provider=build_auth_provider(config),
        mapping_rules=config["role_mapping"],
        default_role=config["default_role"],
        default_org_id="default",
    )

    @app.get("/who")
    async def _who(request: Request):  # pyright: ignore[reportUnusedFunction]
        identity = request.state.identity
        return {
            "role": request.state.role,
            "assigned": identity.roles,
            "lists": parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim),
        }

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        token = idp.token({"sub": subject})
        return await client.get("/who", headers={"Authorization": f"Bearer {token}"})


async def test_the_request_runs_as_the_role_the_directory_group_maps_to(idp):
    answer = await _asks(idp, "alice")
    assert answer.status_code == 200, answer.text
    assert answer.json()["role"] == "analyst"


async def test_a_directory_group_is_an_entry_of_an_entitlement_list(idp):
    answer = await _asks(idp, "alice")
    assert answer.json()["lists"] == {"analyst": {"tables": ["sales.orders"]}}


@pytest.mark.parametrize("subject", ["erin", "nobody", "*", "alice)(uid=*"])
async def test_a_user_in_no_mapped_group_gets_no_role_from_the_directory(idp, subject):
    answer = await _asks(idp, subject)
    assert answer.status_code == 200, answer.text
    assert (answer.json()["role"], answer.json()["assigned"]) == ("visitor", [])


@pytest.mark.parametrize("subject", ["Alice", "ALICE", " alice", "alice ", "ａｌｉｃｅ"])
async def test_a_subject_that_is_the_entrys_name_only_to_the_directory_is_refused(idp, subject):
    answer = await _asks(idp, subject)
    assert answer.status_code == 503, answer.text
    assert answer.json()["detail"] == DIRECTORY_NOT_ASKED


async def test_every_name_of_a_group_is_read(idp, admin):
    named = f"cn=all-pay,ou=token-groups,{_BASE}"
    names = ["all-pay", "provisa:analyst:tables:hr.pay"]
    assert admin.add(named, "groupOfNames", {"cn": names, "member": _ALICE}), admin.result
    try:
        lists = (await _asks(idp, "alice")).json()["lists"]
        assert lists == {"analyst": {"tables": ["hr.pay", "sales.orders"]}}
    finally:
        assert admin.delete(named), admin.result


async def test_the_directory_is_asked_again_only_once_the_cache_time_has_passed(idp, admin, clock):
    assert (await _asks(idp, "alice")).json()["role"] == "analyst"
    # The group keeps a member: groupOfNames allows none.
    assert admin.modify(_FRAUD, {"member": [(MODIFY_ADD, [_ERIN])]}), admin.result
    assert admin.modify(_FRAUD, {"member": [(MODIFY_DELETE, [_ALICE])]}), admin.result
    try:
        clock[0] += 4.9
        assert (await _asks(idp, "alice")).json()["role"] == "analyst"
        clock[0] += 0.1
        assert (await _asks(idp, "alice")).json()["role"] == "visitor"
    finally:
        assert admin.modify(_FRAUD, {"member": [(MODIFY_ADD, [_ALICE])]}), admin.result
        assert admin.modify(_FRAUD, {"member": [(MODIFY_DELETE, [_ERIN])]}), admin.result


@pytest.fixture
def referral(admin):
    """Puts a referral to another server in the directory, and takes it out again."""
    as_an_entry = [("2.16.840.1.113730.3.4.2", True, None)]  # ManageDsaIT: act on it, not follow it
    other = socket.create_server(("127.0.0.1", 0))
    other.settimeout(0.2)
    added: list[str] = []

    def put(dn: str) -> str:
        uri = f"ldap://127.0.0.1:{other.getsockname()[1]}/{dn}"
        ou = dn.split(",")[0].removeprefix("ou=")
        assert admin.add(dn, ["referral", "extensibleObject"], {"ou": ou, "ref": uri}), admin.result
        added.append(dn)
        return dn

    yield put
    for dn in added:
        assert admin.delete(dn, controls=as_an_entry), admin.result
    with other, pytest.raises(TimeoutError):
        other.accept()  # nothing was ever asked of the other server


async def test_a_referral_among_the_groups_is_not_followed_and_refuses_nothing(idp, referral):
    referral(f"ou=more,ou=token-groups,{_BASE}")
    answer = await _asks(idp, "alice")
    assert answer.status_code == 200, answer.text
    assert answer.json()["role"] == "analyst"


@pytest.mark.parametrize("base", ["user_base_dn", "group_base_dn"])
async def test_a_base_that_is_a_referral_refuses_the_request_by_name(idp, referral, base):
    elsewhere = referral(f"ou=elsewhere,{_BASE}")
    answer = await _asks(idp, "alice", _auth_config(**{base: elsewhere}))
    assert answer.status_code == 503, answer.text
    assert answer.json()["detail"] == DIRECTORY_NOT_ASKED


def _closed_port() -> dict:
    from provisa.core.port_lease import lease_port

    return {"server_url": f"ldap://localhost:{lease_port()}"}


@pytest.mark.parametrize(
    "fault",
    [
        _closed_port,
        lambda: {"bind_password": "not-the-admin-password"},
        lambda: {"group_base_dn": f"ou=no-such-groups,{_BASE}"},
        lambda: {"user_base_dn": f"ou=no-such-people,{_BASE}"},
        lambda: {"user_filter": "(|(uid={username})(objectClass=inetOrgPerson))"},
        lambda: {"group_name_attribute": "description"},  # no group here has one
        lambda: {"user_filter": "(userid={username})"},
        lambda: {"user_filter": "(0.9.2342.19200300.100.1.1={username})"},
    ],
    ids=[
        "down",
        "cannot-bind",
        "group-search-fails",
        "user-search-fails",
        "ambiguous-user",
        "group-without-a-name",
        "attribute-by-alias",
        "attribute-by-oid",
    ],
)
async def test_a_directory_that_cannot_answer_refuses_the_request_by_name(idp, fault):
    answer = await _asks(idp, "alice", _auth_config(**fault()))
    assert answer.status_code == 503, answer.text
    assert answer.json()["detail"] == DIRECTORY_NOT_ASKED
