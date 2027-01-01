# Copyright (c) 2026 Kenneth Stott
# Canary: 1b6f2d94-8c3e-4a57-b0d1-7e95a4c26f38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the admin API says of an agent's MCP address (REQ-2465).

Each agent is answered with the address an MCP client reaches it at, to the person who may use it
and to the one who defines it. A save that features a command outside the agent's domains is refused
naming the command and its domain, since the command would never be offered there. An improvement
request that names an agent asks for the entitlement to it, as every other way to an agent does.
"""

# Requirements: REQ-2465, REQ-2219, REQ-2467

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert

from provisa.api.admin import agents_admin
from provisa.api.admin.improvement_objects import Asked, Catalog, Viewer
from provisa.api.errors import ApiError
from provisa.core.repositories import agent as agent_repo
from provisa.core.models import Agent
from provisa.core.schema_org import tracked_webhooks
from provisa.entitlements import runtime as entitled
from tests.unit import test_agents_definition as definition
from tests.unit import test_agents_entitlement_kind as entitlement
from tests.unit.test_agents_definition import _held, _save, db, envs, plane, runtime  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401

org = definition.org
entitled_org = entitlement.org

MCP = "https://acme.example/mcp"


@pytest.fixture
def served_at(monkeypatch):
    monkeypatch.setenv("PROVISA_MCP_PORT", "8101")
    monkeypatch.setenv("PROVISA_MCP_EXTERNAL_URL", MCP)


# --- the address ----------------------------------------------------------------------------------


async def test_each_agent_is_answered_with_its_mcp_address(org, served_at):  # noqa: F811
    saved = await _save("sales_steward", other_domains=["finance"])
    assert saved["mcpAddress"] == f"{MCP}/agents/sales_desk"
    asked = definition._request("seller")
    listed = (await agents_admin.list_agents(asked))["agents"]
    assert {a["name"]: a["mcpAddress"] for a in listed} == {
        a["name"]: f"{MCP}/agents/{a['name']}" for a in listed
    }
    assert "sales_desk" in {a["name"] for a in listed}
    one = await agents_admin.get_agent(asked, "sales_desk")
    assert one["mcpAddress"] == f"{MCP}/agents/sales_desk"


async def test_a_definition_carries_the_address_too(org, served_at):  # noqa: F811
    await _save("sales_steward")
    steward = definition._request("sales_steward")
    read = await agents_admin.get_definition(steward, "sales_desk")
    assert read["mcpAddress"] == f"{MCP}/agents/sales_desk"
    defined = (await agents_admin.list_definitions(steward))["agents"]
    assert all(a["mcpAddress"] == f"{MCP}/agents/{a['name']}" for a in defined)


async def test_there_is_no_address_where_the_mcp_server_is_off(org, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PROVISA_MCP_PORT", "0")
    assert (await _save("sales_steward"))["mcpAddress"] is None


# --- a featured command lies in the agent's domains ---------------------------------------------


async def test_a_featured_command_of_another_domain_is_refused_naming_both(org):  # noqa: F811
    with pytest.raises(ApiError) as refused:
        await _save("sales_steward", other_domains=[])
    assert (refused.value.status_code, refused.value.code) == (
        422,
        "agents.command_outside_domains",
    )
    assert refused.value.params == {
        "name": "sales_desk",
        "command": "of_finance",
        "domain": "finance",
    }
    assert "'of_finance'" in str(refused.value.detail) and "'finance'" in str(refused.value.detail)
    assert await _held(org) is None
    await _save("sales_steward", other_domains=["finance"])
    assert await _held(org) is not None


async def test_a_webhook_and_an_agent_it_uses_are_held_to_the_same(org):  # noqa: F811
    async with org.acquire() as conn:
        await conn.execute_core(insert(tracked_webhooks).values(name="ping", domain_id="finance"))
        await agent_repo.upsert(
            conn, Agent(name="tax_desk", domain_id="finance", roles=["seller"], commands=[])
        )
    for command in ("ping", "tax_desk"):
        with pytest.raises(ApiError) as refused:
            await _save("sales_steward", other_domains=[], commands=[command])
        assert refused.value.code == "agents.command_outside_domains"
        assert refused.value.params["command"] == command
        await _save("sales_steward", other_domains=["finance"], commands=[command])


# --- an improvement request that names an agent -------------------------------------------------


async def _asked_about(org_: Any, name: str, user: str = "alice") -> dict[str, Any]:
    identity = entitlement._identity(user, "viewer")
    with entitled.entitlements_scope(identity):
        async with org_.db.acquire() as conn:
            catalog = Catalog(conn, org_.state, "acme", Viewer("viewer", None))
            return await catalog.find(Asked("agent", name))


async def test_a_request_names_only_an_agent_its_person_is_entitled_to(entitled_org):
    entitled_org.state.multitenancy = True
    assert (await _asked_about(entitled_org, "sales_desk"))["name"] == "sales_desk"
    # The role is granted all three; the person's own list leaves two out.
    await entitlement._hold(entitled_org, ["finance.tax_desk"])
    assert (await _asked_about(entitled_org, "tax_desk"))["name"] == "tax_desk"
    for name in ("sales_desk", "vault", "no_such_agent"):
        with pytest.raises(ApiError) as refused:
            await _asked_about(entitled_org, name)
        assert (refused.value.status_code, refused.value.code) == (
            404,
            "improvement_request.object_not_found",
        )
    # Another person of the role, with no list, is what the role is granted.
    assert (await _asked_about(entitled_org, "sales_desk", user="bob"))["name"] == "sales_desk"
