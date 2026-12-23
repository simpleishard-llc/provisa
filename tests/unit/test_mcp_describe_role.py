# Copyright (c) 2026 Kenneth Stott
# Canary: bfc3daba-6c18-468e-b356-6862170aa3e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MCP describe_role (REQ-2082): an agent learns the role it acts as -- a meta-role with its
members -- with what its rights let it do, and the roles it may switch to, each with its
description; never a row rule, mask, grant or condition, nor why a result was narrowed."""

# Requirements: REQ-2082

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from provisa.api import catalog_commands

pytestmark = pytest.mark.unit

_SECRETS = ("region = 'eu'", "SECRET_MASK", "salary", "cost_center")


@pytest.fixture(autouse=True)
def _no_stored_ai_keys(monkeypatch):
    """Listing the tools asks whether the organization has a Jev key (REQ-1395); the states
    here hold no model store to ask, so the organization is said to have stored none."""

    async def stored(_db):
        return {}

    monkeypatch.setattr("provisa.core.org_secrets.read_org_api_keys", stored)


def _state():
    meta = "meta:analyst+region+region__eu"
    return SimpleNamespace(
        roles={
            "analyst": {
                "id": "analyst",
                "description": "Queries the sales domain.",
                "capabilities": ["query_development"],
                "domain_access": ["sales"],
            },
            "steward": {
                "id": "steward",
                "description": "Governs the sales domain.",
                "capabilities": ["masking_config"],
                "domain_access": ["sales"],
            },
            meta: {"id": meta, "description": "Acts as analyst (Queries the sales domain.)"},
        },
        meta_roles={meta: ("analyst",)},
        meta_qualifiers={meta: ("region", "region__eu")},
        settings_overrides={
            "derived_roles": [{"attribute": "region", "description": "The member's region."}]
        },
        platform_roles={},
        config=SimpleNamespace(derived_roles=[]),
        # What a role is granted or denied, which the answer must never carry.
        masking_rules={("orders", "analyst"): {"salary": "SECRET_MASK"}},
        rls_contexts={"analyst": SimpleNamespace(rules={1: "region = 'eu'"})},
        column_grants={"cost_center": ["steward"]},
    )


def test_the_answer_is_the_role_and_what_it_is_for():
    out = catalog_commands.describe_role(_state(), "analyst", {"analyst"})
    assert out == {
        "role": {"id": "analyst", "description": "Queries the sales domain."},
        "can_do": {
            "across_the_org": ["use the query development features (query_development)"],
            "in_every_domain": [],
            "in_domains": [],
        },
        "can_switch_to": [{"id": "analyst", "description": "Queries the sales domain."}],
    }


def _can_do(state, role="analyst"):
    return catalog_commands.describe_role(state, role, {role})["can_do"]


def test_what_a_role_can_do_is_said_by_domain_and_across_the_org():
    state = _state()
    state.roles["analyst"]["capabilities"] = ["create_view", "glossary_rw", "org_settings"]
    assert _can_do(state) == {
        "across_the_org": ["change this organization's settings (org_settings)"],
        "in_every_domain": [],
        "in_domains": [
            {
                "domains": ["sales"],
                "actions": [
                    "create views and metrics (create_view)",
                    "edit the glossary (glossary_rw)",
                ],
            }
        ],
    }
    state.roles["analyst"]["domain_access"] = ["*"]
    assert _can_do(state)["in_domains"] == []
    assert len(_can_do(state)["in_every_domain"]) == 2


def test_a_right_is_paired_with_the_domains_of_the_role_that_carries_it():
    """Two roles never add up to a right in a domain neither gives it in."""
    state = _state()
    meta = "meta:analyst+steward"
    state.roles["analyst"].update(capabilities=["create_view"], domain_access=["finance"])
    state.meta_roles[meta] = ("analyst", "steward")
    state.meta_qualifiers[meta] = ()
    state.roles[meta] = {"id": meta, "description": "both"}
    assert _can_do(state, meta)["in_domains"] == [
        {"domains": ["finance"], "actions": ["create views and metrics (create_view)"]},
        {"domains": ["sales"], "actions": ["set column masks (masking_config)"]},
    ]


def test_a_right_granted_or_removed_since_shows_when_it_is_asked_again():
    state = _state()
    state.roles["analyst"]["capabilities"] = ["create_view"]
    assert "create_view" in json.dumps(_can_do(state))
    state.roles["analyst"]["capabilities"] = []
    assert "create_view" not in json.dumps(_can_do(state))


def test_a_right_about_the_data_served_is_not_said():
    """Naming full results, or what sees the governance columns, says why a result is narrowed."""
    state = _state()
    state.roles["analyst"]["capabilities"] = ["full_results", "view_governance", "no_aggregations"]
    assert _can_do(state) == {"across_the_org": [], "in_every_domain": [], "in_domains": []}


def test_the_platform_rights_are_read_from_the_deployment_s_own_roles():
    state = _state()
    state.platform_roles = {"analyst": {"capabilities": ["platform_settings", "create_view"]}}
    said = _can_do(state)["across_the_org"]
    assert "change the whole deployment's settings (platform_settings)" in said
    assert "create_view" not in json.dumps(_can_do(state))


def test_every_right_has_its_words():
    from provisa.security import can_do
    from provisa.security.rights import Capability

    rights = {c.value for c in Capability}
    can_do.check_said(rights)
    with pytest.raises(RuntimeError, match="a_new_right"):
        can_do.check_said(rights | {"a_new_right"})


async def test_the_sql_command_gives_the_same_answer():
    state = _state()
    rows = await catalog_commands.describe_role_command({}, state, "analyst")
    assert json.loads(rows[0]["can_do"]) == _can_do(state)
    assert catalog_commands.role_from_rows(rows) == catalog_commands.describe_role(
        state, "analyst", {"analyst"}
    )


def test_a_meta_role_names_its_members_and_its_derived_roles():
    meta = "meta:analyst+region+region__eu"
    out = catalog_commands.describe_role(_state(), meta, {"analyst", "region", "region__eu"})
    assert out["members"] == [
        {"id": "analyst", "description": "Queries the sales domain."},
        {"id": "region", "description": "The member's region."},
        {"id": "region__eu", "description": "Held when the user's region is eu"},
    ]


def test_no_rule_mask_grant_or_condition_is_in_the_answer():
    meta = "meta:analyst+region+region__eu"
    text = json.dumps(
        catalog_commands.describe_role(_state(), meta, {"analyst", "region", "region__eu"})
    )
    assert not [s for s in _SECRETS if s in text]
    assert "capabilities" not in text and "domain_access" not in text


def test_a_role_not_held_is_not_offered():
    out = catalog_commands.describe_role(_state(), "analyst", {"analyst"})
    assert "steward" not in json.dumps(out)


def test_a_remote_caller_may_switch_to_what_its_token_holds_and_its_derived_roles(monkeypatch):
    from provisa.api.mcp import server
    from provisa.auth import derived_roles

    state = _state()
    identity = SimpleNamespace(user_id="u1", roles=["analyst"])
    monkeypatch.setattr(
        derived_roles, "principal_of", lambda _s, _i: ({}, {"region__eu": "region", "region": ""})
    )
    i_token = server._request_identity.set(identity)
    r_token = server._request_role.set("analyst")
    m_token = server._request_may_name.set(["analyst"])
    try:
        held = server.switchable_roles(state)
    finally:
        server._request_identity.reset(i_token)
        server._request_role.reset(r_token)
        server._request_may_name.reset(m_token)
    assert held == {"analyst", "region", "region__eu"}
    assert "steward" not in held


def test_a_stdio_caller_may_switch_to_the_pinned_roles(monkeypatch):
    from provisa.api.mcp import server

    monkeypatch.setattr(server, "_pinned_stdio_role", lambda: "analyst, steward")
    assert server.switchable_roles(_state()) == {"analyst", "steward"}


async def test_the_server_offers_the_tool():
    from provisa.api.mcp.server import build_mcp_server
    from tests.unit.test_mcp_server import _make_state

    names = {t.name for t in await build_mcp_server(_make_state()).list_tools()}
    assert "describe_role" in names
