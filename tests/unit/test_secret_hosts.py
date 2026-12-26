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
import logging
import os
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote

import pytest
from sqlalchemy import insert

from provisa.api.admin import _secret_hosts as sh
from provisa.api.errors import ApiError
from provisa.api.mcp import request_credentials as rc
from provisa.core import schema_admin, secrets_store
from provisa.core.secret_address import is_readable
from provisa.core.secret_address import read as hosts_of
from provisa.core.secret_hosts import destinations, names_in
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
        assert await sh.source_refusal(_info(("PG", "third.example")), _input(B)) is not None
        assert await sh.source_refusal(_info(("OTHER", B)), _input(B)) is not None
        assert await sh.source_refusal(_info(("PG", B)), _input(B)) is None
        # The host is one of the secret's own from here on: no later save of it asks again.
        assert await sh.source_refusal(_info(), _input(B)) is None
        assert await sh.source_refusal(_info(), _input("third.example")) is not None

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


def _openapi(host: str) -> dict:
    auth = {"type": "bearer", "token": "${secret:PG}"}
    return {"source_id": "s", "spec_path": f"https://{host}/openapi.json", "auth_config": auth}


#: Each route that connects with a source's settings: its handler, its body for a host, and what it
#: connects with, by where it is looked up.
_ROUTES = {
    "openapi register": (
        "openapi_router.register_openapi_source",
        "OpenAPIRegisterRequest",
        _openapi,
        "provisa.api.admin.openapi_router._load_and_register",
    ),
    "openapi preview": (
        "openapi_router.preview_openapi_spec",
        "OpenAPIPreviewRequest",
        _openapi,
        "provisa.openapi.loader.load_spec",
    ),
    "graphql": (
        "graphql_remote_router.register_graphql_remote_source",
        "GraphQLRemoteSourceRequest",
        lambda host: {
            "source_id": "s",
            "url": f"https://{host}/graphql",
            "auth": {"type": "bearer", "token": "${secret:PG}"},
        },
        "provisa.graphql_remote.introspect.introspect_schema",
    ),
    "grpc": (
        "grpc_remote_router.register_grpc_remote_source",
        "GrpcRemoteRegisterRequest",
        lambda host: {
            "source_id": "s",
            "proto_path": "/x.proto",
            "server_address": f"{host}:443",
            "auth_config": {"type": "bearer", "token": "${secret:PG}"},
        },
        "provisa.api.admin.grpc_remote_router._load_and_register",
    ),
    "dbt register": (
        "dbt_router.register_dbt_source",
        "DbtRegisterRequest",
        lambda host: {
            "source_id": "s",
            "spec": "cloud",
            "host": f"https://{host}",
            "token": "${secret:PG}",
        },
        "provisa.api.admin.dbt_router.latest_manifest",
    ),
    "dbt preview": (
        "dbt_router.preview_dbt_manifest",
        "DbtSpec",
        lambda host: {"spec": "cloud", "host": f"https://{host}", "token": "${secret:PG}"},
        "provisa.api.admin.dbt_router.latest_manifest",
    ),
}


@pytest.mark.parametrize("route", _ROUTES)
class TestEachRouteThatConnects:
    async def _call(self, monkeypatch, route: str, host: str, fails: Exception):
        """The route's refusal, and what stands where it would connect."""
        import importlib

        handler, model, body, connects = _ROUTES[route]
        module, _, name = handler.partition(".")
        router = importlib.import_module(f"provisa.api.admin.{module}")
        monkeypatch.setattr(router, "require_capability_request", lambda *a, **k: None)
        connect = AsyncMock(side_effect=fails)
        if connects.endswith("load_spec"):
            connect = MagicMock(side_effect=fails)
        monkeypatch.setattr(connects, connect)
        given = getattr(router, model)(**body(host))
        with pytest.raises(ApiError) as raised:
            await getattr(router, name)(request=_info().context["request"], body=given)
        return raised.value, connect

    async def test_a_secret_saved_for_another_host_is_not_sent(self, admin, monkeypatch, route):
        await _put(admin, hosts=[A], replace=False)
        refused, connect = await self._call(monkeypatch, route, B, AssertionError("connected"))
        assert (refused.status_code, refused.code) == (409, sh.CODE)
        connect.assert_not_called()

    async def test_a_refused_sign_in_does_not_repeat_the_credential(
        self, admin, monkeypatch, caplog, route
    ):
        marker = "zq7-Marker/9f3@x!"
        await _put(admin, value=marker, hosts=[A], replace=False)
        unauthorized = type(
            "HTTPStatusError", (Exception,), {"response": SimpleNamespace(status_code=401)}
        )
        with caplog.at_level(logging.DEBUG):
            refused, connect = await self._call(
                monkeypatch, route, A, unauthorized(f"for {marker}")
            )
        connect.assert_called()
        assert refused.status_code == 422 and "the sign-in failed" in str(refused.detail)
        assert marker not in f"{refused.detail}{refused.params}{caplog.text}"


class TestPollysOtherChanges:
    """A webhook, a model's address, a field on a page: nothing there compares the host."""

    _HOOK = {
        "mutation": "mutation($u: String!, $s: String!) { createTrigger(url: $u, secret: $s) { id } }",
        "variables": {"u": f"https://{B}/hook", "s": "${secret:PG}"},
    }
    _FILL = {
        "route": "/admin",
        "actions": [{"do": "fill", "target": {"testId": "x"}, "value": "${secret:PG}"}],
    }
    _ROUTE = {"method": "PUT", "path": "/admin/orgs/acme/x", "body": {"key": "${secret:PG}"}}

    @pytest.mark.parametrize(
        ("tool", "call"),
        [("admin_mutation", _HOOK), ("navigate", _FILL), ("admin_request", _ROUTE)],
    )
    async def test_a_secret_kept_for_a_host_is_not_used_there(self, admin, tool, call):
        await _put(admin, hosts=[A], replace=False)
        why = await rc.kept_for_a_host(tool, call)
        assert why is not None and "PG" in why and A in why

    async def test_one_held_to_no_host_is(self, admin):
        await _put(admin)
        assert await rc.kept_for_a_host("admin_mutation", self._HOOK) is None

    @pytest.mark.parametrize("field", ["createSource", "updateSource"])
    async def test_a_sources_save_asks_for_itself(self, admin, field):
        await _put(admin, hosts=[A], replace=False)
        call = {
            "mutation": f"mutation($i: SourceInput!) {{ {field}(input: $i) {{ success }} }}",
            "variables": {"i": {"id": "s", "host": B, "password": "${secret:PG}"}},
        }
        assert await rc.kept_for_a_host("admin_mutation", call) is None

    async def test_a_source_saved_beside_another_change_does_not_carry_it(self, admin):
        await _put(admin, hosts=[A], replace=False)
        both = {
            "mutation": 'mutation { createSource(input: {password: "${secret:PG}"}) { success } '
            'createTrigger(secret: "${secret:PG}") { id } }'
        }
        assert await rc.kept_for_a_host("admin_mutation", both) is not None
