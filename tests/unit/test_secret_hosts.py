# Copyright (c) 2026 Kenneth Stott
# Canary: be53f508-de16-4ab1-869e-0d2c648d0e59
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A secret entered in the credentials form for one host is used for another only once the user
confirms it, and one that exists is replaced only on purpose (REQ-2457 rules 3 and 4)."""

# Requirements: REQ-2457

from __future__ import annotations

import base64
import json
import os
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import pytest
from sqlalchemy import insert

from provisa.api.admin import _secret_hosts as sh
from provisa.api.errors import ApiError
from provisa.core import schema_admin, secrets_store
from provisa.core.secret_hosts import destinations, hosts_of, is_readable, names_in
from provisa.core.secrets_runtime import configure_secrets, reset_secrets
from provisa.core.secrets_store import ORG_OWNER, SecretExists
from tests.unit.test_landing_ttl_admin import _db, _mutation, _source_input

ORG = "acme"
A, B = "db.example.com", "other.example"


class TestTheHostOfAnAddress:
    @pytest.mark.parametrize(
        ("address", "hosts"),
        [
            ("db.example.com", [A]),
            ("DB.Example.com:5432", [A]),
            ("a.example:9092, b.example:9092", ["a.example", "b.example"]),
            ("https://db.example.com/x?y=1", [A]),
            ("https://db.example.com@evil.example/x", ["evil.example"]),
            ("https://user;x@evil.example", ["evil.example"]),
            ("https://db.example.com#@evil.example", [A]),
            ("[2001:db8::1]:5432", ["2001:db8::1"]),
            ("s3://bucket/key", ["s3://bucket"]),
        ],
    )
    def test_it_is_the_one_connected_to(self, address, hosts):
        assert hosts_of(address) == hosts

    def test_a_host_named_by_a_parameter_counts(self):
        assert "evil.example" in hosts_of(f"jdbc:postgresql://{A}/x?host=evil.example")

    def test_a_look_alike_is_shown_as_dns_asks_for_it(self):
        [host] = hosts_of("https://\u0435xample.com")  # a Cyrillic first letter
        assert host.startswith("xn--")

    def test_text_that_is_no_host_is_not_shown_as_one(self):
        assert not is_readable("db.example.com (your bank)")
        assert is_readable(A) and is_readable("s3://bucket")

    def test_every_address_among_the_settings_counts(self):
        settings = {"host": A, "mapping": {"deep": [{"token_url": f"https://{B}/token"}]}}
        assert destinations("x", settings) == [A, B]

    def test_references_are_found_however_deep(self):
        assert names_in({"mapping": {"auth": {"token": "Bearer ${secret:T}"}}}) == {"T"}


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PROVISA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    configure_secrets("provisa")
    yield
    reset_secrets()


@pytest.fixture
async def admin(control_plane, vault, monkeypatch):
    db = control_plane.platform
    async with db.acquire() as conn:
        await conn.execute_core(insert(schema_admin.orgs).values(id=ORG, name=ORG))
    monkeypatch.setattr(secrets_store, "_request_org", lambda: (db, ORG))
    return db


async def _put(admin, name="PG", value="first", **kw):
    return await secrets_store.put(admin, ORG, name, value, owner_id=ORG_OWNER, **kw)


async def _value(admin, name="PG") -> str:
    return await secrets_store.value_of(admin, ORG, name, owner_id=ORG_OWNER)


class TestNoSilentOverwrite:
    async def test_a_name_that_exists_is_told_and_left_alone(self, admin):
        await _put(admin, hosts=[A], replace=False)
        with pytest.raises(SecretExists) as raised:
            await _put(admin, value="second", hosts=[B], replace=False)
        assert raised.value.info.as_dict()["hosts"] == [A]
        assert "second" not in str(raised.value)
        held = await secrets_store.describe(admin, ORG, "PG", owner_id=ORG_OWNER)
        assert held is not None and held.as_dict()["hosts"] == [A]
        assert await _value(admin) == "first"

    async def test_it_is_replaced_when_asked(self, admin):
        await _put(admin, hosts=[A], replace=False)
        replaced = await _put(admin, value="second", hosts=[B], replace=True)
        assert replaced.as_dict()["hosts"] == [B]
        assert await _value(admin) == "second"

    async def test_the_secrets_page_keeps_the_hosts_it_was_entered_for(self, admin):
        await _put(admin, hosts=[A], replace=False)
        assert (await _put(admin, value="rotated")).as_dict()["hosts"] == [A]


def _info(*agreed: tuple[str, str]) -> Any:
    headers = {sh.CONFIRMED_HEADER: quote(json.dumps(agreed))} if agreed else {}
    state = SimpleNamespace(identity=None)
    return SimpleNamespace(context={"request": SimpleNamespace(headers=headers, state=state)})


def _input(host: str, **kw):
    source = _source_input(change_signal="ttl", cache_ttl=60)
    source.host, source.password = host, "${secret:PG}"
    for name, value in kw.items():
        setattr(source, name, value)
    return source


class TestAnotherHost:
    async def test_the_host_it_was_entered_for_is_not_asked_about(self, admin):
        await _put(admin, hosts=[A], replace=False)
        assert await sh.source_refusal(_info(), _input(A)) is None

    async def test_another_is_refused_naming_the_secret_and_both(self, admin):
        await _put(admin, hosts=[A], replace=False)
        refused = await sh.source_refusal(_info(), _input(B))
        assert refused is not None and not refused.success
        assert refused.code == sh.CODE
        assert cast(dict, refused.params)["uses"] == [
            {"name": "PG", "saved_for": [A], "used_for": [B]}
        ]
        assert all(named in refused.message for named in ("PG", A, B))

    async def test_a_reference_nested_in_the_mapping_is_held_to_it_too(self, admin):
        await _put(admin, hosts=[A], replace=False)
        nested = _input(
            A,
            password=None,
            mapping_json=json.dumps(
                {"auth": {"token_url": f"https://{B}/t", "client_secret": "${secret:PG}"}}
            ),
        )
        assert await sh.source_refusal(_info(), nested) is not None

    async def test_the_users_confirmation_is_for_that_secret_and_host_alone(self, admin):
        await _put(admin, hosts=[A], replace=False)
        assert await sh.source_refusal(_info(("PG", B)), _input(B)) is None
        assert await sh.source_refusal(_info(("PG", "third.example")), _input(B)) is not None
        assert await sh.source_refusal(_info(("OTHER", B)), _input(B)) is not None

    async def test_a_secret_saved_on_the_secrets_page_is_held_to_no_host(self, admin):
        await _put(admin)
        assert await sh.source_refusal(_info(), _input(B)) is None

    async def test_a_rest_route_refuses_the_same(self, admin):
        await _put(admin, hosts=[A], replace=False)
        request = _info().context["request"]
        body = {"url": f"https://{B}/graphql", "auth": {"type": "bearer", "token": "${secret:PG}"}}
        with pytest.raises(ApiError) as raised:
            await sh.require_saved_for(request, "graphql_remote", body)
        assert (raised.value.status_code, raised.value.code) == (409, sh.CODE)
        confirmed = _info(("PG", B)).context["request"]
        await sh.require_saved_for(confirmed, "graphql_remote", body)

    @pytest.mark.parametrize("mutation", ["create_source", "update_source"])
    async def test_nothing_is_connected_or_written_before_the_answer(
        self, admin, control_plane, mutation
    ):
        await _put(admin, hosts=[A], replace=False)
        async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
            m, p = _mutation(db)
            add_pool = AsyncMock()
            with (
                p,
                patch("provisa.api.admin.capabilities.require_capability", return_value=None),
                patch("provisa.api.admin.schema_mutation._add_source_pool", add_pool),
                patch("provisa.api.admin.schema_mutation.engine_unreachable", return_value=None),
                patch(
                    "provisa.api.admin.schema_mutation._refuse_over_source_limit",
                    new=AsyncMock(return_value=None),
                ),
            ):
                source = _input(B)
                if mutation == "create_source":
                    source.id = "new"
                result = await getattr(cast(Any, m), mutation)(_info(), source)
        assert (result.success, result.code) == (False, sh.CODE)
        add_pool.assert_not_awaited()
