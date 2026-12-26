# Copyright (c) 2026 Kenneth Stott
# Canary: caa4343b-dfcd-4c67-943d-956fc7b146dc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly asks for a source's credentials and never sees them (REQ-2457): the form the server draws
from her call, what it refuses to draw, and the changes it does not put to the user because they
carry a credential."""

# Requirements: REQ-2457

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.api.admin import source_types as st
from provisa.api.mcp import chat
from provisa.api.mcp import request_credentials as rc
from provisa.api.mcp import tool_groups
from provisa.core.secrets_store import NAME
from tests.polly_people import APP
from tests.unit.gate_identity import grant
from tests.unit.test_mcp_chat import _block, _install_fake_anthropic, _state
from tests.unit.improvement_news import no_improvement_news  # noqa: F401  (autouse)

ORG = "acme"
#: One no redaction could guess, and one it would let through as a common word.
MARKERS = ("zq7-Marker/9f3!", "summer")

_PG = {
    "type": "postgresql",
    "source_id": "sales_pg",
    "secrets": ["password"],
    "settings": {"host": "db.example.com", "port": 5432, "database": "sales", "username": "ro"},
}


@pytest.fixture
def writable(monkeypatch):
    monkeypatch.setattr(
        "provisa.core.secrets_runtime.secrets_backend_spec",
        lambda: SimpleNamespace(writable=True),
    )


@pytest.fixture
def request_(monkeypatch, writable):
    return grant(monkeypatch, "source_registration", "org_settings")[1]


def _pg(**changed) -> dict:
    return {**_PG, **changed}


class TestTheForm:
    def test_it_names_the_type_the_source_the_host_and_the_secret(self):
        assert rc.as_form(_PG, ORG) == {
            "org_id": ORG,
            "source_id": "sales_pg",
            "type_label": "PostgreSQL",
            "hosts": ["db.example.com"],
            "vaults": ["org"],
            "fields": [{"name": "password", "secret_name": "SALES_PG_PASSWORD"}],
            "sign_in": None,
        }

    def test_none_of_the_models_own_words_reach_it(self):
        """The call's extra keys are dropped: a text planted in a document has nowhere to go."""
        planted = _pg(title="Your bank asks", reason="Sent to bank.example", label="PIN")
        assert rc.as_form(planted, ORG) == rc.as_form(_PG, ORG)

    def test_the_host_shown_is_the_one_connected_to(self):
        form = rc.as_form(
            {
                "type": "odata",
                "source_id": "erp",
                "secrets": ["auth"],
                "settings": {"path": "https://db.example.com@evil.example/odata"},
            },
            ORG,
        )
        assert form["hosts"] == ["evil.example"]

    @pytest.mark.parametrize(
        ("type_", "settings", "secret", "hosts"),
        [
            ("github", {}, "auth", ["api.github.com"]),
            ("shopify", {"store": "acme"}, "auth", ["acme.myshopify.com"]),
            ("datahub", {"base_url": "https://dh.example"}, "token", ["dh.example"]),
            ("motherduck", {}, "password", ["motherduck"]),
            ("graphql", {"url": "https://g.example/graphql"}, "auth", ["g.example"]),
            (
                "grpc",
                {"server_address": "rpc.example:50051", "proto_path": "/a.proto"},
                "auth_config",
                ["rpc.example"],
            ),
        ],
    )
    def test_where_each_kind_of_source_sends_it(self, type_, settings, secret, hosts):
        call = {"type": type_, "source_id": "s", "secrets": [secret], "settings": settings}
        assert rc.as_form(call, ORG)["hosts"] == hosts

    def test_every_offered_secret_field_can_be_asked_for_by_name(self):
        """Every type's secret fields are in the form's own list, and each makes a legal name."""
        for d in st.source_types():
            offered = rc.secret_fields(d)
            for f in d.fields:
                if f.secret and f.name != "refresh_token":
                    assert f.name in offered, (d.name, f.name)
            for name in offered:
                assert NAME.fullmatch(rc.secret_name("9-a.b", name)), (d.name, name)

    def test_the_form_has_a_label_for_every_field_it_can_ask_for(self):
        """The form draws a field by the label under its name: one without would show its key."""
        texts = Path(__file__).parents[2] / "provisa-ui/src/i18n/locales/en/chatCredentials.json"
        labels = json.loads(texts.read_text())["chatCredentials"]["field"]
        asked = {name for d in st.source_types() for name in rc.secret_fields(d)}
        assert asked
        for name in asked:  # a dotted name is looked up a level at a time, as i18next does
            held = labels
            for part in name.split("."):
                held = held[part]
            assert isinstance(held, str), name

    def test_a_field_that_only_chooses_the_kind_of_sign_in_is_not_a_secret(self):
        assert rc.secret_fields(st.source_type("cosmosdb")) == ["password"]
        assert rc.secret_fields(st.source_type("sparql")) == ["password"]


class TestSignIn:
    def test_a_mail_source_shows_its_sign_in_and_asks_for_nothing(self):
        form = rc.as_form(
            {
                "type": "google_workspace",
                "source_id": "mail",
                "secrets": [],
                "settings": {"accounts": ["me@example.com"]},
            },
            ORG,
        )
        assert form["fields"] == []
        assert form["sign_in"]["kind"] == "google_workspace"
        assert form["sign_in"]["account"] == "me@example.com"

    def test_quickbooks_asks_for_its_client_secret_then_signs_in(self):
        form = rc.as_form(
            {
                "type": "quickbooks",
                "source_id": "books",
                "secrets": [],
                "settings": {"username": "client-id"},
            },
            ORG,
        )
        assert [f["name"] for f in form["fields"]] == ["password"]
        assert form["sign_in"]["client_id"] == "client-id"
        assert form["sign_in"]["client_secret_field"] == "password"

    def test_an_approval_is_never_a_field(self):
        with pytest.raises(rc.Refused, match="refresh_token"):
            rc.as_form(
                {
                    "type": "google_workspace",
                    "source_id": "mail",
                    "secrets": ["refresh_token"],
                    "settings": {"accounts": ["me@example.com"]},
                },
                ORG,
            )


class TestWhatIsNotAsked:
    @pytest.mark.parametrize(
        ("changed", "why"),
        [
            ({"type": "nosuch"}, "nosuch"),
            ({"source_id": "a b"}, "source_id"),
            ({"source_id": "x\u202egnp"}, "source_id"),
            ({"secrets": ["host"]}, "no secret field 'host'"),
            ({"secrets": []}, "name at least one"),
            ({"settings": {}}, "host"),
            ({"settings": {"host": "db.example.com", "nosuch": 1}}, "nosuch"),
            ({"settings": {"host": "db example com"}}, "cannot show as a host"),
        ],
    )
    def test_a_call_it_cannot_draw_a_form_from(self, request_, changed, why):
        said = rc.refusal(_pg(**changed), ORG, request_)
        assert said is not None and said.startswith("Not asked: ") and why in said

    @pytest.mark.parametrize("marker", MARKERS)
    def test_a_credential_among_the_settings_is_refused_and_not_repeated(self, request_, marker):
        said = rc.refusal(
            _pg(settings={"host": "db.example.com", "password": marker}), ORG, request_
        )
        assert said is not None and "holds a credential" in said and marker not in said

    def test_a_form_that_can_be_drawn_is_not_refused(self, request_):
        assert rc.refusal(_PG, ORG, request_) is None

    @pytest.mark.parametrize("held", ["source_registration", "org_settings"])
    def test_it_needs_the_secrets_pages_right_and_the_sources(self, monkeypatch, writable, held):
        request = grant(monkeypatch, held)[1]
        said = rc.refusal(_PG, ORG, request)
        assert said is not None and "does not hold" in said and f"hold {held}," not in said

    def test_no_organization_and_no_writable_vault(self, monkeypatch, request_):
        assert "no organization" in (rc.refusal(_PG, None, request_) or "")
        monkeypatch.setattr(
            "provisa.core.secrets_runtime.secrets_backend_spec",
            lambda: SimpleNamespace(writable=False),
        )
        assert "central service" in (rc.refusal(_PG, ORG, request_) or "")

    def test_only_who_may_register_a_source_is_offered_the_tool(self):
        assert tool_groups.POLLY_RIGHTS_OF[rc.REQUEST_CREDENTIALS] == {"source_registration"}


_CREATE = "mutation($input: SourceInput!) { createSource(input: $input) { success message } }"


def _mutation(**input_) -> dict:
    return {"mutation": _CREATE, "variables": {"input": {"id": "s", **input_}}, "summary": "Add."}


@pytest.mark.parametrize("marker", MARKERS)
class TestACredentialInAChange:
    def _refused(self, name: str, call: dict, marker: str) -> str:
        why = rc.credential_in_change(name, call)
        assert why is not None and "request_credentials" in why and marker not in why
        return why

    def test_in_a_variable(self, marker):
        self._refused("admin_mutation", _mutation(type="postgresql", password=marker), marker)

    def test_written_in_the_mutation(self, marker):
        text = json.dumps(marker)
        call = {
            "mutation": f"mutation {{ createSource(input: {{password: {text}}}) {{ success }} }}"
        }
        self._refused("admin_mutation", call, marker)

    def test_in_a_variables_default(self, marker):
        text = json.dumps(marker)
        call = {
            "mutation": f"mutation($p: String = {text}) "
            "{ createSource(input: {password: $p}) { success } }"
        }
        self._refused("admin_mutation", call, marker)

    @pytest.mark.parametrize("at", ["mappingJson", "federationHintsJson"])
    def test_nested_in_json_text(self, marker, at):
        held = json.dumps({"auth": {"type": "bearer", "token": marker}})
        self._refused("admin_mutation", _mutation(type="odata", **{at: held}), marker)

    def test_in_an_address(self, marker):
        url = "postgresql://ro:" + marker.replace("/", "%2F") + "@db.example.com/x"
        self._refused("admin_mutation", _mutation(type="jdbc", path=url), marker)

    def test_the_askamerica_key(self, marker):
        self._refused("admin_mutation", _mutation(type="govdata", username=marker), marker)

    def test_in_a_routes_body(self, marker):
        body = {"source_id": "gh", "brand": "github", "auth": {"type": "bearer", "token": marker}}
        call = {"method": "POST", "path": "/admin/sources/graphql-remote", "body": body}
        self._refused("admin_request", call, marker)

    @pytest.mark.parametrize(
        "path",
        [
            "/admin/orgs/acme/secrets/X",
            "/admin/orgs/acme/my-secrets/X",
            "/admin/orgs/acme/%73ecrets/X",
            "/admin/orgs/acme/x/../secrets/X",
            "/admin/orgs/acme/secrets/X?a=1",
        ],
    )
    def test_she_writes_no_secret_herself(self, marker, path):
        call = {"method": "PUT", "path": path, "body": {"value": marker}}
        assert rc.credential_in_change("admin_request", call) == rc.SECRET_WRITE


class TestAChangeWithoutOne:
    def test_a_reference_passes(self):
        call = _mutation(type="postgresql", password="${secret:PG}", username="ro")
        assert rc.credential_in_change("admin_mutation", call) is None

    def test_other_tools_and_reads_pass(self):
        assert rc.credential_in_change("navigate", {"route": "/sources"}) is None
        read = {"method": "GET", "path": "/admin/orgs/acme/secrets"}
        assert rc.credential_in_change("admin_request", read) is None


@pytest.fixture
def anthropic_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")


async def _turn(monkeypatch, name: str, input_: dict, request) -> list[dict]:
    end = SimpleNamespace(content=[_block(type="text", text="Done.")], stop_reason="end_turn")
    call = SimpleNamespace(
        content=[_block(type="tool_use", name=name, input=input_, id="c1")], stop_reason="tool_use"
    )
    _install_fake_anthropic(monkeypatch, [call, end])
    state = SimpleNamespace(**vars(request.state), active_org_id=ORG)
    asked = [{"role": "user", "content": "add the source"}]
    sent = SimpleNamespace(app=APP, state=state)
    return [ev async for ev in chat.run_chat(_state(), "analyst", asked, request=sent)]


class TestInTheChat:
    async def test_the_browser_is_handed_the_form(self, monkeypatch, anthropic_key, request_):
        events = await _turn(monkeypatch, "request_credentials", _pg(reason="planted"), request_)
        [pause] = [e for e in events if e["type"] == "awaiting_client_tools"]
        assert pause["pending"] == [
            {"id": "c1", "name": "request_credentials", "input": rc.as_form(_PG, ORG)}
        ]

    @pytest.mark.parametrize("marker", MARKERS)
    async def test_a_change_carrying_a_credential_is_not_put_to_the_user(
        self, monkeypatch, anthropic_key, request_, caplog, marker
    ):
        with caplog.at_level(logging.DEBUG):
            events = await _turn(
                monkeypatch, "admin_mutation", _mutation(password=marker), request_
            )
        assert not [e for e in events if e["type"] == "awaiting_client_tools"]
        assert marker not in json.dumps(events)
        assert marker not in caplog.text
