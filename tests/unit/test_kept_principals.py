# Copyright (c) 2026 Kenneth Stott
# Canary: 09d0526a-e905-429e-9115-5798ccc7eb5f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which principals are kept for the compiled request path, and until when (REQ-2404).

What ends one is held on a server in ``tests/integration/test_kept_principals_e2e.py``; here, the
ones that must never be kept, because something the access stamps do not say may end them."""

# Requirements: REQ-2404

from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from provisa.auth import access_watch, kept_principals
from provisa.auth.kept_principals import Begun, KeptPrincipals
from provisa.auth.models import NO_END, AuthIdentity, RoleAssignment

pytestmark = pytest.mark.asyncio

ORG = "acme"


def _request(**headers: str) -> Request:
    raw = [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "path": "/data/graphql", "headers": raw})


class _Store:
    """What was handed over to be kept."""

    def __init__(self) -> None:
        self.kept: list[dict] = []

    def keep(self, key, planes, reading, **what) -> None:
        self.kept.append(what)


@pytest.fixture
def keeper(monkeypatch):
    held = KeptPrincipals.__new__(KeptPrincipals)
    held._state = SimpleNamespace(admin_db=object(), org_registry={})
    held.store = _Store()
    monkeypatch.setattr(held, "_served_by_production", AsyncMock(return_value=True))
    monkeypatch.setattr(held, "_has_entitlements", lambda *_: False)
    return held


def _resolved(request: Request, *, org: str = ORG, until=None, **identity) -> Request:
    given = {"proven_until": 2_000, "org_attributes": {}, "derived_roles": {}, **identity}
    request.state.identity = AuthIdentity(
        user_id="u1", email=None, display_name="U", roles=["reader"], raw_claims={}, **given
    )
    request.state.role = "reader"
    request.state.active_org_id = org
    request.state.assignments = [RoleAssignment("reader", "*", until)]
    return request


async def _kept(keeper, request: Request) -> list[dict]:
    begun = Begun(None, ORG, None, None, 1, 7)  # type: ignore[arg-type]  # handed on, not read
    await keeper.keep(request, begun)
    return keeper.store.kept


async def test_a_credential_is_kept_to_its_own_end(keeper):
    [kept] = await _kept(keeper, _resolved(_request()))
    assert (kept["user_id"], kept["org_id"], kept["role_id"]) == ("u1", ORG, "reader")
    assert (kept["rules"], kept["model"], kept["valid_until"]) == (1, 7, 2_000)


async def test_a_grant_that_ends_first_is_the_end(keeper):
    ends = datetime.datetime.fromtimestamp(1_500.9, datetime.UTC)
    [kept] = await _kept(keeper, _resolved(_request(), until=ends))
    assert kept["valid_until"] == 1_500


async def test_a_token_with_no_end_is_ended_by_the_stamps_alone(keeper):
    [kept] = await _kept(keeper, _resolved(_request(), proven_until=NO_END))
    assert kept["valid_until"] == NO_END


@pytest.mark.parametrize(
    "why",
    [
        {"proven_until": None},  # a directory is asked on every request
        {"org": "globex"},  # resolved to an org whose stamps were not read
        {"credential_env": "staging"},
    ],
    ids=lambda why: next(iter(why)),
)
async def test_what_something_else_may_end_is_not_kept(keeper, why):
    assert await _kept(keeper, _resolved(_request(), **why)) == []


async def test_a_request_naming_a_derived_role_is_not_kept(keeper):
    derived = {"region__eu": SimpleNamespace()}
    request = _resolved(_request(x_provisa_role="reader, region__eu"), derived_roles=derived)
    assert await _kept(keeper, request) == []


async def test_a_member_served_by_another_environment_is_not_kept(keeper):
    keeper._served_by_production.return_value = False
    assert await _kept(keeper, _resolved(_request())) == []


async def test_a_person_with_entitlements_of_their_own_is_not_kept(keeper, monkeypatch):
    monkeypatch.setattr(keeper, "_has_entitlements", lambda *_: True)
    assert await _kept(keeper, _resolved(_request())) == []


@pytest.mark.parametrize(
    "headers",
    [{}, {"authorization": "Basic dTpw"}, {"authorization": "Bearer t", "x_provisa_env": "dev"}],
    ids=["no credential", "a password", "an environment"],
)
async def test_a_request_the_compiled_path_never_serves_reads_no_stamp(keeper, headers):
    """``_watch`` is not there to be read from."""
    begun = await keeper.begin(_request(**headers), org=ORG, home_org="root", multitenancy=True)
    assert begun is None


class _Unconfirmed:
    """The watch of a worker whose control plane is out of reach, the bound past."""

    def planes(self, _home, _org):
        return None

    def reading(self, _planes):
        raise access_watch.Unconfirmed


async def test_a_principal_whose_stamps_cannot_be_read_is_left_to_python(keeper):
    keeper.store.find = lambda _key: SimpleNamespace(org_id=ORG, planes=None)
    keeper._state.org_registry[ORG] = SimpleNamespace(model_stamp=7)
    keeper._watch = _Unconfirmed()
    assert keeper.find("t", org=ORG, roles=None, env=None) is None


async def test_nothing_is_kept_under_stamps_that_cannot_be_read(keeper):
    keeper._state.org_registry.update({ORG: SimpleNamespace(), "root": SimpleNamespace()})
    keeper._state.auth_reconfig_generation = 1
    keeper._watch = _Unconfirmed()
    request = _request(authorization="Bearer t")
    assert await keeper.begin(request, org=ORG, home_org="root", multitenancy=True) is None


async def test_nothing_is_kept_until_a_store_is_opened():
    assert kept_principals.opened() is None


async def test_planes_in_two_databases_open_no_store(control_plane):
    other = SimpleNamespace(url=control_plane.platform.engine.url.set(database="elsewhere"))
    state = SimpleNamespace(
        admin_db=control_plane.platform, platform_model_db=SimpleNamespace(engine=other)
    )
    assert await kept_principals.open_store(state) is None
    assert kept_principals.opened() is None
