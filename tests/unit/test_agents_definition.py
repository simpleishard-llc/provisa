# Copyright (c) 2026 Kenneth Stott
# Canary: d572219f-da3a-4817-af28-5c93272775df
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent is an object of the model (REQ-2465): a named setup of the MCP server for one subject.

It sits in one domain and is written only with ``agent_rw`` there. A role not granted it is told of
no such agent; one that is granted it is offered what of its domains and commands it may itself use.
It travels in a configuration and an environment's tree, carries tags, and what it names is kept: a
rename moves the name in it, and a removal is refused naming it. An import shows its text first.

It is offered to a person: an org's public visitor is refused as anyone not signed in is. A load
into an environment that creates, changes or removes one asks ``agent_rw`` in its domain.
"""

# Requirements: REQ-2465

from __future__ import annotations

import contextlib
import copy
import types
from contextvars import ContextVar
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import delete, insert, select, update

import provisa.api.app as appmod
from provisa.agents import ask_your_data
from provisa.api.admin import agents_admin, environments_router, schema_mutation
from provisa.api.admin.env_rights import bound_rights
from provisa.api.admin.schema_query import Query
from provisa.api.admin.types import TagAssignmentInput
from provisa.api.demo_sandbox import visitor_user_id
from provisa.api.errors import ApiError
from provisa.auth.models import public_visitor_id
from provisa.core import env_approvals, env_repo
from provisa.core.builtin_commands import shipped_kinds
from provisa.core.env_deploy import deploy_tree
from provisa.core.env_merge import merge_model
from provisa.core.env_project import project
from provisa.core.models import Agent, TagAssignment
from provisa.core.repositories import agent as agent_repo
from provisa.core.repositories import integrity
from provisa.core.repositories import tag as tag_repo
from provisa.core.repositories.integrity import ObjectRef
from provisa.core.schema_org import agents, domains, roles, tag_assignments, tags, tracked_webhooks
from provisa.entitlements import runtime as runtime_of_entitlements
from provisa.entitlements import store as entitlement_store
from provisa.security.rights import PUBLIC_ROLE
from tests.unit import test_apply_writes_org_naming as apply_tests
from tests.unit.test_admin_deletes_need_the_domain import plane  # noqa: F401
from tests.unit.test_apply_writes_org_naming import db, runtime  # noqa: F401
from tests.unit.test_library_tags_stay_with_their_environment import envs  # noqa: F401

SCHEMA = "org_default"
SHIPPED = sorted(shipped_kinds())[0]
ROLES = {
    "sales_steward": {"capabilities": ["agent_rw"], "domain_access": ["sales"]},
    "finance_steward": {"capabilities": ["agent_rw"], "domain_access": ["finance"]},
    "steward": {"capabilities": ["agent_rw"], "domain_access": ["*"]},
    "seller": {
        "capabilities": ["command_execution", "query_development"],
        "domain_access": ["sales"],
    },
    # Inherits from seller, and so holds the grants made to it.
    "junior": {
        "capabilities": ["command_execution", "query_development"],
        "domain_access": ["sales"],
        "parents": ["seller"],
    },
    "table_editor": {"capabilities": ["table_registration"], "domain_access": ["*"]},
    "outsider": {"capabilities": ["command_execution"], "domain_access": ["*"]},
    PUBLIC_ROLE: {"capabilities": ["query_development"], "domain_access": ["sales"]},
}
QUARTER_CLOSE = {
    "name": "quarter-close",
    "files": {
        "SKILL.md": "---\nname: quarter-close\ndescription: Closing a quarter.\n---\nCheck refunds.\n",
        "references/dates.md": "Q1 ends in March.\n",
    },
}
DESK: dict[str, Any] = {
    "domain_id": "sales",
    "other_domains": ["finance"],
    "roles": ["seller"],
    "commands": ["of_sales", "of_finance"],
    "instructions": "Answer in euros.",
    "skills": [QUARTER_CLOSE],
    "opening_message": "Ask me about sales.",
    "suggested_questions": ["What sold best?"],
    "chat_page": True,
}


def _request(role_id: str, user_id: str = "u1") -> Any:
    identity = types.SimpleNamespace(user_id=user_id, roles=[role_id], acting_roles=[role_id])
    return types.SimpleNamespace(
        headers={},
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id),
    )


def _info(role_id: str) -> Any:
    return types.SimpleNamespace(context={"request": _request(role_id)})


def _command(name: str, domain_id: str) -> dict[str, Any]:
    return {"name": name, "domain_id": domain_id, "visible_to": ["seller", "outsider"]}


def _bind_person(monkeypatch) -> None:
    """Every request here is one person's, whose sign-in carries no entitlement list: the auth
    middleware binds them for each call."""
    person = runtime_of_entitlements.EntitlementRequest("u1", {}, "")
    bound = ContextVar("bound", default=person)
    monkeypatch.setattr(runtime_of_entitlements, "_current", bound)


def _serve_roles(monkeypatch) -> None:
    held = {k: {"id": k, **v, "own_domain_access": v["domain_access"]} for k, v in ROLES.items()}
    monkeypatch.setattr(appmod.state, "roles", held, raising=False)


@pytest.fixture
async def org(plane, monkeypatch):  # noqa: F811
    """The plane's sales and finance domains and their commands, and the roles above."""

    async def _refresh() -> None:
        return None

    async def _rebuild(*, if_stale: bool) -> bool:
        assert if_stale  # a change of an agent's text alone builds nothing
        return False

    monkeypatch.setattr(schema_mutation, "_refresh_config_tags", _refresh)
    monkeypatch.setattr(appmod, "_rebuild_schemas", _rebuild)
    _bind_person(monkeypatch)
    _serve_roles(monkeypatch)
    monkeypatch.setattr(
        appmod.state,
        "tracked_functions",
        {n: _command(n, d) for n, d in (("of_sales", "sales"), ("of_finance", "finance"))},
        raising=False,
    )
    monkeypatch.setattr(appmod.state, "tracked_webhooks", {}, raising=False)
    monkeypatch.setattr(
        appmod.state,
        "role_chains",
        {k: [k, *v.get("parents", [])] for k, v in ROLES.items()},
        raising=False,
    )
    async with plane.acquire() as conn:
        for role_id in ROLES.keys() - {PUBLIC_ROLE}:  # the schema seeds that one
            await conn.execute_core(insert(roles).values(id=role_id, description=role_id))
    return plane


async def _save(role_id: str, name: str = "sales_desk", **changed: Any) -> dict:
    body = agents_admin.AgentBody(**{**DESK, **changed})
    return await agents_admin.save_definition(_request(role_id), name, body)


async def _held(store, name: str = "sales_desk") -> dict | None:
    async with store.acquire() as conn:
        return await agent_repo.get(conn, name)


# --- what it is -----------------------------------------------------------------------------------


async def test_only_its_name_domain_and_roles_are_required(org):
    body = agents_admin.AgentBody(domain_id="sales", roles=["seller"])
    await agents_admin.save_definition(_request("sales_steward"), "bare", body)
    assert await _held(org, "bare") == {
        "name": "bare",
        "domain_id": "sales",
        "other_domains": [],
        "roles": ["seller"],
        "commands": [],
        "instructions": None,
        "skills": [],
        "opening_message": None,
        "suggested_questions": [],
        "chat_page": False,
        "contract": None,
        "settings": [],
        "layout": [],
        "purpose": None,
        "update_when": None,
        "views": [],
        "hints": {},  # none declared (REQ-2478)
        "sites": [],
        # An agent that reasons is a plan of one step done by the model (REQ-2479).
        "plan": [{"name": "answer", "does": "model"}],
    }


@pytest.mark.parametrize(
    "wrong",
    [
        {"plan": []},
        {"plan": [{"name": "sales", "does": "command"}]},
        {"plan": [{"name": "a", "does": "model"}, {"name": "b", "does": "model"}]},
        {"roles": []},
        {"domain_id": ""},
        {"name": "Sales Desk"},
        {"other_domains": ["sales"]},
        {"commands": ["of_sales", "of_sales"]},
        {"code": "print(1)"},
        {"tables": ["orders"]},
    ],
)
def test_a_definition_that_is_not_an_agent_is_refused(wrong):
    with pytest.raises(ValidationError):
        Agent(**{"name": "sales_desk", **DESK, **wrong})


@pytest.mark.parametrize(
    ("changed", "kind"),
    [
        ({"other_domains": ["nowhere"]}, "domain"),
        ({"roles": ["nobody"]}, "role"),
        ({"roles": ["*"]}, "role"),
        ({"commands": ["nothing"]}, "command"),
    ],
)
async def test_naming_what_does_not_exist_is_refused_by_name(org, changed, kind):
    with pytest.raises(ApiError) as refused:
        await _save("sales_steward", **changed)
    assert (refused.value.status_code, refused.value.code) == (422, "agents.unknown_reference")
    assert refused.value.params["kind"] == kind
    assert await _held(org) is None


async def test_a_command_provisa_ships_may_be_featured(org):
    await _save("sales_steward", commands=[SHIPPED])
    held = await _held(org)
    assert held is not None and held["commands"] == [SHIPPED]


# --- the right to define one ----------------------------------------------------------------------


async def test_defining_one_asks_agent_rw_in_its_domain(org):
    for role_id in ("finance_steward", "table_editor", "seller"):
        with pytest.raises(ApiError) as refused:
            await _save(role_id)
        assert refused.value.status_code == 403
    assert await _held(org) is None
    answer = await _save("sales_steward")
    assert answer["uri"].endswith("/sales/agents/sales_desk")
    assert answer["instructions"] == "Answer in euros."


async def test_a_definition_that_was_read_can_be_sent_back(org):
    """The form edits what it read: all of it is accepted, saved or drawn, but the name and the
    address, which the request's own address gives."""
    await _save("sales_steward")
    stored = await _held(org)
    read = await agents_admin.get_definition(_request("sales_steward"), "sales_desk")
    body = agents_admin.AgentBody(
        **{k: v for k, v in read.items() if k not in ("name", "uri", "mcpAddress")}
    )
    await agents_admin.preview_page(_request("sales_steward"), "sales_desk", body)
    await agents_admin.save_definition(_request("sales_steward"), "sales_desk", body)
    assert await _held(org) == stored


async def test_a_steward_of_one_domain_reads_the_shipped_agent_and_its_page(org):
    """Its definition and the page it draws, to copy; saving it is refused (REQ-2465)."""
    listed = (await agents_admin.list_definitions(_request("sales_steward")))["agents"]
    read = next(a for a in listed if a["shipped"])
    assert read["instructions"] and read["layout"]
    sent = {
        k: v for k, v in read.items() if k not in ("name", "uri", "mcpAddress", "known", "shipped")
    }
    body = agents_admin.AgentBody(**sent)
    drawn = await agents_admin.preview_page(_request("sales_steward"), read["name"], body)
    assert [b["widget"] for b in drawn["page"]["layout"]] == [b["widget"] for b in read["layout"]]
    with pytest.raises(ApiError) as refused:
        await agents_admin.save_definition(_request("sales_steward"), read["name"], body)
    assert refused.value.status_code == 403
    with pytest.raises(ApiError) as undrawn:
        await agents_admin.preview_page(_request("seller"), read["name"], body)
    assert undrawn.value.status_code == 403


async def test_moving_one_asks_the_right_in_both_domains(org):
    # Its sales command stays behind: an agent features no command outside its domains (REQ-2465).
    moved = {"domain_id": "finance", "other_domains": [], "commands": ["of_finance"]}
    await _save("sales_steward")
    for role_id in ("sales_steward", "finance_steward"):
        with pytest.raises(ApiError) as refused:
            await _save(role_id, **moved)
        assert refused.value.status_code == 403
    await _save("steward", **moved)
    held = await _held(org)
    assert held is not None and held["domain_id"] == "finance"


def _as_absent(refused: Any, name: str) -> None:
    """Refused as an agent that does not exist is: by its name alone."""
    assert (refused.value.status_code, refused.value.code) == (404, "agents.not_found")
    assert refused.value.params == {"name": name}
    assert refused.value.detail == f"No agent named {name!r}"


async def test_deleting_one_asks_the_right_in_its_domain(org):
    await _save("sales_steward")
    with pytest.raises(ApiError) as refused:
        await agents_admin.delete_definition(_request("finance_steward"), "sales_desk")
    _as_absent(refused, "sales_desk")
    assert await _held(org) is not None
    await agents_admin.delete_definition(_request("sales_steward"), "sales_desk")
    assert await _held(org) is None


async def test_definitions_are_read_by_the_stewards_of_their_domain(org):
    await _save("sales_steward")
    for role_id, names in (("sales_steward", ["sales_desk"]), ("finance_steward", [])):
        listed = (await agents_admin.list_definitions(_request(role_id)))["agents"]
        # The one Provisa ships is an example to each of them.
        assert [(a["name"], a["shipped"]) for a in listed] == [
            (ask_your_data.NAME, True),
            *((name, False) for name in names),
        ]
    with pytest.raises(ApiError) as refused:
        await agents_admin.get_definition(_request("seller"), "sales_desk")
    assert refused.value.status_code == 403
    for name in ("sales_desk", "no_such"):
        with pytest.raises(ApiError) as absent:
            await agents_admin.get_definition(_request("finance_steward"), name)
        _as_absent(absent, name)


# --- who is offered it, and what ------------------------------------------------------------------


async def _own(request: Any) -> list[dict]:
    """The organization's agents offered; the one Provisa ships is test_agents_ask_your_data.py's."""
    offers = (await agents_admin.list_agents(request))["agents"]
    return [a for a in offers if not a["shipped"]]


async def test_a_role_not_granted_it_does_not_see_it_and_is_refused_its_address(org):
    await _save("sales_steward")
    for role_id in ("outsider", "sales_steward"):
        assert await _own(_request(role_id)) == []
        with pytest.raises(ApiError) as ungranted:
            await agents_admin.get_agent(_request(role_id), "sales_desk")
        with pytest.raises(ApiError) as absent:
            await agents_admin.get_agent(_request(role_id), "no_such")
        assert (ungranted.value.status_code, ungranted.value.code) == (404, "agents.not_found")
        assert absent.value.code == ungranted.value.code


async def test_a_public_visitor_is_refused_though_its_role_is_granted_it(org):
    await _save("sales_steward", roles=[PUBLIC_ROLE])
    visitor = _request(PUBLIC_ROLE, public_visitor_id("acme"))
    for asked in (
        agents_admin.list_agents(visitor),
        agents_admin.get_agent(visitor, "sales_desk"),
        agents_admin.get_agent(visitor, "no_such"),
    ):
        with pytest.raises(ApiError) as refused:
            await asked
        assert (refused.value.status_code, refused.value.code) == (401, "auth.required")
    # The same role held by a person who signed in.
    [offer] = await _own(_request(PUBLIC_ROLE))
    assert offer["name"] == "sales_desk"


@pytest.mark.parametrize(
    "user_id", [visitor_user_id("acme"), "anonymous"], ids=["sandbox visitor", "no sign-in"]
)
async def test_a_sandbox_visitor_and_a_deployment_with_no_sign_in_are_offered_theirs(org, user_id):
    await _save("sales_steward")
    [offer] = await _own(_request("seller", user_id))
    assert offer["name"] == "sales_desk"
    assert await agents_admin.get_agent(_request("seller", user_id), "sales_desk") == offer
    assert await _own(_request("outsider", user_id)) == []


async def test_a_granted_role_is_offered_only_what_it_may_itself_use(org):
    """seller reaches sales alone: the finance domain and its command are left out."""
    await _save("sales_steward")
    offer = await agents_admin.get_agent(_request("seller"), "sales_desk")
    assert offer["domains"] == ["sales"]
    assert offer["commands"] == ["of_sales"]
    assert offer["openingMessage"] == "Ask me about sales."
    assert offer["suggestedQuestions"] == ["What sold best?"]
    assert offer["chatPage"] is True
    assert not {"instructions", "skills", "roles"} & offer.keys()
    assert await _own(_request("seller")) == [offer]


async def test_a_role_that_inherits_from_a_granted_one_is_offered_it(org):
    await _save("sales_steward")
    [offer] = await _own(_request("junior"))
    assert offer["name"] == "sales_desk"


async def test_a_command_provisa_ships_is_offered_to_a_role_assigned_it(org, monkeypatch):
    """The commands Provisa ships are served beside the registered ones (load_tracked_commands)."""
    from provisa.core import builtin_commands

    shipped = next(c for c in builtin_commands.declared() if c["name"] == SHIPPED)
    served = {**shipped, "kind": shipped["kind"], "visible_to": ["seller"], "domain_id": "sales"}
    monkeypatch.setitem(appmod.state.tracked_functions, SHIPPED, served)
    await _save("sales_steward", commands=[SHIPPED])
    offer = await agents_admin.get_agent(_request("seller"), "sales_desk")
    assert offer["commands"] == [SHIPPED]


# --- what it names is kept ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "key"),
    [
        ("domain", "sales"),
        ("domain", "finance"),
        ("role", "seller"),
        ("command", "of_sales"),
        ("webhook", "of_finance"),
    ],
)
async def test_removing_what_it_names_says_which_agents_use_it(org, kind, key):
    await _save("sales_steward")
    async with org.acquire() as conn:
        blocking = await integrity.guard(conn, ObjectRef(kind, key))
    assert ObjectRef("agent", "sales_desk") in [d.ref for d in blocking]


async def test_deleting_a_featured_command_is_refused_naming_the_agent(org):
    from provisa.core.repositories import function as function_repo

    await _save("sales_steward")
    async with org.acquire() as conn:
        with pytest.raises(function_repo.CommandDeleteRefused, match="sales_desk"):
            await function_repo.delete_function(conn, "of_sales")
    await _save("sales_steward", commands=[])
    async with org.acquire() as conn:
        assert await function_repo.delete_function(conn, "of_sales")


async def test_renaming_a_domain_or_a_command_moves_the_name_in_it(org):
    await _save("sales_steward", commands=["of_sales"])
    async with org.acquire() as conn:
        async with conn.transaction():
            await integrity.rekey(conn, "domain", "finance", "money")
            await integrity.rekey(conn, "domain", "sales", "selling")
            await integrity.rekey(conn, "command", "of_sales", "best_sellers")
    held = await _held(org)
    assert held is not None
    assert (held["domain_id"], held["other_domains"]) == ("selling", ["money"])
    assert held["commands"] == ["best_sellers"]


# --- tags -----------------------------------------------------------------------------------------


def _catalog_of_the_acting_role(monkeypatch) -> None:
    """Which columns a caller is served is REQ-2152's own tests: no table is read here."""
    from provisa.api.admin import schema_query
    from provisa.api.admin.catalog_scope import CatalogScope

    monkeypatch.setattr(
        schema_query,
        "catalog_scope",
        lambda info: CatalogScope(
            whole=False,
            reach=None,
            served={},
            governance=False,
            role=info.context["request"].state.role,
        ),
    )


async def test_its_steward_tags_it_and_only_its_readers_read_the_tag(org, monkeypatch):
    await _save("sales_steward")
    async with org.acquire() as conn:
        await conn.execute_core(insert(tags).values(id="reviewed", applies_to=["agent"]))
    on = TagAssignmentInput(tag_id="reviewed", object_type="agent", agent_name="sales_desk")
    mutation = schema_mutation.Mutation()
    with pytest.raises(PermissionError):
        await mutation.assign_tag(_info("finance_steward"), on)
    result = await mutation.assign_tag(_info("sales_steward"), on)
    assert result.success, result.message
    _catalog_of_the_acting_role(monkeypatch)
    for role_id, seen in (
        ("sales_steward", ["sales_desk"]),
        ("seller", ["sales_desk"]),
        ("junior", ["sales_desk"]),
        ("outsider", []),
        ("finance_steward", []),
    ):
        read = await Query().tag_assignments(_info(role_id))
        assert [a.agent_name for a in read] == seen, role_id
    await agents_admin.delete_definition(_request("sales_steward"), "sales_desk")
    async with org.acquire() as conn:
        assert (await conn.execute_core(select(tag_assignments.c.id))).fetchall() == []


# --- configuration and environments ---------------------------------------------------------------


def _config() -> dict[str, Any]:
    role = {"capabilities": [], "domain_access": ["sales"], "description": "Sells."}
    return {
        "sources": [],
        "tables": [],
        "domains": [{"id": "sales"}, {"id": "finance"}],
        "roles": [{"id": "seller", **role}],
        "tags": [{"id": "reviewed", "applies_to": ["agent"]}],
        "tag_assignments": [
            {"tag_id": "reviewed", "object_type": "agent", "agent_name": "sales_desk"}
        ],
        "agents": [{"name": "sales_desk", **DESK, "commands": []}],
    }


async def test_a_configuration_carries_it_and_its_tags(control_plane, monkeypatch):
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.store_config import store_model, with_store_model
    from tests.unit.test_column_rules_in_config import _store

    raw = _config()
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(raw), conn)
        model = await store_model(conn)
        [written] = model["agents"]
        assert Agent.model_validate(written) == Agent.model_validate(raw["agents"][0])
        assert [a["agent_name"] for a in model["tag_assignments"]] == ["sales_desk"]
        await apply_config(parse_config_dict(with_store_model(raw, model)), conn)
        assert (await store_model(conn))["agents"] == model["agents"]


async def test_an_environments_tree_carries_it_and_a_deploy_reads_it_back(org):
    from provisa.core.env_deploy import DeployError, _decompose, _existing_ids, _roles_after

    await _save("sales_steward")
    async with org.acquire() as conn:
        # The plane names each command in both registries; a command has one address.
        await conn.execute_core(delete(tracked_webhooks))
        await conn.execute_core(insert(tags).values(id="reviewed", applies_to=["agent"]))
        await tag_repo.assign(
            conn, TagAssignment(tag_id="reviewed", object_type="agent", agent_name="sales_desk")
        )
        held = await agent_repo.get(conn, "sales_desk")
        tree = await project(conn, SCHEMA)
        assert [t["tag_id"] for t in tree["agents/sales_desk.yaml"]["tags"]] == ["reviewed"]
        ids = await _existing_ids(conn, SCHEMA)
        rows = _decompose(tree, ids, await _roles_after(conn, SCHEMA, tree))
        assert rows["agents"] == [held]
        assert [t["object_key"] for t in rows["tag_assignments"]] == ["agent:sales_desk"]
        tree["agents/sales_desk.yaml"]["commands"] = ["nothing"]
        with pytest.raises(DeployError, match="nothing"):
            _decompose(tree, ids, await _roles_after(conn, SCHEMA, tree))


async def test_a_promoted_agent_is_the_same_in_the_target_and_undone_with_it(
    control_plane, monkeypatch
):
    """A deploy of the source's tree gives the target the agent and its tag as they were; a deploy
    of the tree it held before, which is what an undo loads, takes them away again."""
    from provisa.core.config_loader import apply_config, parse_config_dict
    from tests.unit.test_column_rules_in_config import _store

    raw = _config()
    raw["agents"][0]["commands"] = [SHIPPED]
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict({**raw, "agents": [], "tag_assignments": []}), conn)
        before = await project(conn, SCHEMA)
        await apply_config(parse_config_dict(raw), conn)
        held = await agent_repo.get(conn, "sales_desk")
        promoted = await project(conn, SCHEMA)
    target = control_plane.org()
    _serve_roles(monkeypatch)
    right = agents_admin.agent_change_right(bound_rights(_request("sales_steward")))
    for tree, agent, tagged in (
        (before, None, []),
        (promoted, held, ["agent:sales_desk"]),
        (before, None, []),
    ):
        await deploy_tree(target, "default", None, tree, ref="test", agent_right=right)
        async with target.acquire() as conn:
            assert await agent_repo.get(conn, "sales_desk") == agent
            keys = await conn.execute_core(select(tag_assignments.c.object_key))
            assert [k for (k,) in keys.fetchall()] == tagged


async def test_a_deploy_that_removes_one_takes_it_out_of_peoples_lists(control_plane, monkeypatch):
    _serve_roles(monkeypatch)
    target = control_plane.org()
    absent = await _load_model(target, monkeypatch, agents=[])
    held = await _load_model(target, monkeypatch)
    listed = ["sales.sales_desk", "sales.other"]
    async with target.acquire() as conn:
        await entitlement_store.set_list(
            conn, "ada", "seller", "agents", listed, set_by="ops", reason="r"
        )
        await conn.execute_core(
            update(roles)
            .where(roles.c.id == "seller")
            .values(default_entitlements={"agents": listed, "domains": ["sales"]})
        )
    right = agents_admin.agent_change_right(bound_rights(_request("sales_steward")))
    for tree, kept in ((held, tuple(listed)), (absent, ("sales.other",)), (held, ("sales.other",))):
        await deploy_tree(
            target, "default", None, copy.deepcopy(tree), ref="test", agent_right=right
        )
        async with target.acquire() as conn:
            assert await entitlement_store.held_list(conn, "ada", "seller", "agents") == kept
            given = await conn.execute_core(
                select(roles.c.default_entitlements).where(roles.c.id == "seller")
            )
            assert given.scalar_one() == {"agents": list(kept), "domains": ["sales"]}


async def _load_model(store, monkeypatch, **changed: Any) -> dict[str, dict[str, Any]]:
    """``store`` holds the configuration, its agent and tags as ``changed`` says; its tree."""
    from provisa.core.config_loader import apply_config, parse_config_dict

    schema = store.search_path
    async with _unbound_secrets(monkeypatch), store.acquire() as conn:
        await apply_config(parse_config_dict({**_config(), "tag_assignments": [], **changed}), conn)
        return await project(conn, schema)


@contextlib.asynccontextmanager
async def _unbound_secrets(monkeypatch):
    from provisa.core import secrets_providers, secrets_store

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    yield


def _refuses(refused: Any) -> None:
    assert (refused.value.status_code, refused.value.code) == (403, "agents.change_not_permitted")
    assert refused.value.params["name"] == "sales_desk"
    assert "sales_desk" in str(refused.value)


async def test_a_load_that_changes_one_asks_agent_rw_in_its_domain(control_plane, monkeypatch):
    """Created, changed, moved and removed by a deploy, which is what an undo and a pull are."""
    _serve_roles(monkeypatch)
    store = control_plane.org()
    [desk] = _config()["agents"]
    absent = await _load_model(store, monkeypatch, agents=[])
    held = await _load_model(store, monkeypatch)
    path = "agents/sales_desk.yaml"
    edited = {**held, path: {**held[path], "instructions": "Answer in dollars."}}
    moved = {**held, path: {**held[path], "domain_id": "finance", "other_domains": []}}
    assert held[path]["instructions"] == desk["instructions"]

    async def _deploy(tree: dict, role_id: str | None) -> None:
        right = (
            None
            if role_id is None
            else agents_admin.agent_change_right(bound_rights(_request(role_id)))
        )
        await deploy_tree(
            store, "default", None, copy.deepcopy(tree), ref="test", agent_right=right
        )

    for tree, refused_to, allowed_to in (
        (edited, ("finance_steward", "table_editor"), "sales_steward"),
        (absent, ("finance_steward", "table_editor"), "sales_steward"),
        (held, ("finance_steward", "table_editor"), "sales_steward"),
        # Moved: the domain it leaves and the one it joins.
        (moved, ("finance_steward", "sales_steward"), "steward"),
    ):
        before = await _held(store)
        for role_id in refused_to:
            with pytest.raises(ApiError) as refused:
                await _deploy(tree, role_id)
            _refuses(refused)
        # A caller that hands over nobody's right writes nothing either.
        with pytest.raises(RuntimeError, match="sales_desk"):
            await _deploy(tree, None)
        assert await _held(store) == before
        await _deploy(tree, allowed_to)
        assert await _held(store) != before
        # As it stands now, the same tree changes no agent and asks nothing.
        await _deploy(tree, "table_editor")
        await _deploy(tree, None)


async def test_a_merge_that_changes_one_asks_agent_rw_in_its_domain(envs, monkeypatch):  # noqa: F811
    _serve_roles(monkeypatch)
    prod, dev = envs
    await _load_model(prod, monkeypatch, agents=[])
    await _load_model(dev, monkeypatch)

    async def _merge(role_id: str, source: str | None, target: str | None) -> None:
        right = agents_admin.agent_change_right(bound_rights(_request(role_id)))
        await merge_model(prod, "default", source, target, removals=True, agent_right=right)

    # Into prod it creates the agent; from prod, emptied again, it removes dev's.
    with pytest.raises(ApiError) as refused:
        await _merge("finance_steward", "dev", None)
    _refuses(refused)
    assert await _held(prod) is None
    await _merge("sales_steward", "dev", None)
    assert await _held(prod) == await _held(dev)
    async with prod.acquire() as conn:
        await agent_repo.delete(conn, "sales_desk")
    with pytest.raises(ApiError) as refused:
        await _merge("finance_steward", None, "dev")
    _refuses(refused)
    assert await _held(dev) is not None
    await _merge("sales_steward", None, "dev")
    assert await _held(dev) is None


async def test_approving_a_merge_that_changes_one_asks_the_approver(
    control_plane,
    envs,  # noqa: F811
    monkeypatch,
):
    """The approval is the write (REQ-1504): one the approver may not make leaves it waiting."""
    _serve_roles(monkeypatch)
    prod, dev = envs
    await _load_model(prod, monkeypatch, agents=[])
    await _load_model(dev, monkeypatch)
    platform = control_plane.platform
    asked = await env_approvals.request_merge(
        platform, prod, "default", source_env="dev", target_env="prod", requested_by="dev"
    )

    async def _approve(role_id: str) -> dict:
        return await env_approvals.decide(
            platform,
            prod,
            "default",
            asked["id"],
            approve=True,
            decided_by="reviewer",
            agent_right=agents_admin.agent_change_right(bound_rights(_request(role_id))),
        )

    with pytest.raises(ApiError) as refused:
        await _approve("finance_steward")
    _refuses(refused)
    waiting = await env_approvals.get_request(platform, "default", asked["id"])
    assert waiting is not None and waiting["state"] == env_approvals.REQUESTED
    assert await _held(prod) is None
    assert (await _approve("sales_steward"))["state"] == env_approvals.APPLIED
    assert await _held(prod) is not None


class _Applied(Exception):
    """The apply was reached and its caller held the right."""


@pytest.mark.parametrize("door", ["deploy", "undo", "redo", "pull", "merge", "approve"])
async def test_every_door_of_a_load_hands_over_its_callers_right(monkeypatch, door):
    er = environments_router
    _serve_roles(monkeypatch)
    row = {"deployed_sha": "b" * 40, "redo_sha": "c" * 40, "origin_sha": None}
    waiting = {
        "source_env": "dev",
        "target_env": "prod",
        "source_ref": None,
        "retire_source": False,
    }

    def _answers(value: Any) -> Any:
        async def _answer(*_args: Any, **_kwargs: Any) -> Any:
            return value

        return _answer

    async def _apply(*_args: Any, agent_right: Any, **_kwargs: Any) -> None:
        agent_right("sales_desk", frozenset({"sales"}))
        raise _Applied

    for name, value in (
        ("_guard", "u1"),
        ("_guard_decision", "u1"),
        ("get_env", None),
        ("_guard_within", "u1"),
        ("_confined", None),
        ("_known", row),
        ("_member_count", 1),
        ("_remote_of", "https://git.example/acme.git"),
        ("_remotely", None),
        ("_request_or_404", waiting),
    ):
        monkeypatch.setattr(er, name, _answers(value))
    monkeypatch.setattr(er, "_admin_pool", lambda: "platform")
    for name in ("deploy_tree", "merge_model"):
        monkeypatch.setattr(er, name, _apply)
    monkeypatch.setattr(env_approvals, "decide", _apply)
    monkeypatch.setattr(env_approvals, "is_protected", _answers(False))
    monkeypatch.setattr("provisa.api.admin.orgs_router._org_model_db", _answers("model"))
    synced = {"local": "b" * 40, "remote": "d" * 40, "behind": 1, "diverged": False}
    for name, value in (
        ("resolve_sha", "a" * 40),
        ("files_at", {}),
        ("parent_of", "a" * 40),
        ("step_toward", "c" * 40),
        ("merge_base", "b" * 40),
        ("sync_state", synced),
    ):
        monkeypatch.setattr(env_repo, name, lambda *_a, _value=value: _value)

    async def _through(role_id: str) -> None:
        request = _request(role_id)
        if door == "deploy":
            await er.deploy_into_environment(request, "acme", "dev", er.DeployBody(ref="dev"))
        elif door == "undo":
            await er.undo_environment(request, "acme", "dev")
        elif door == "redo":
            await er.redo_environment(request, "acme", "dev")
        elif door == "pull":
            await er.pull_environment(request, "acme", "dev")
        elif door == "merge":
            body = er.MergeBody(from_env="dev", message="done")
            await er.merge_into_environment(request, "acme", "prod", body)
        else:
            await er.decide_merge_request(request, "acme", 7, er.DecideBody(approve=True))

    with pytest.raises(ApiError) as refused:
        await _through("finance_steward")
    _refuses(refused)
    with pytest.raises(_Applied):
        await _through("sales_steward")


async def test_rebuilding_a_model_from_its_configuration_takes_the_agents_first(org):
    """reset_model empties the model; an agent goes before the domains and roles it names."""
    from provisa.core.config_loader import reset_model

    await _save("sales_steward")
    async with org.acquire() as conn:
        async with conn.transaction():
            await reset_model(conn)
        assert await agent_repo.list_all(conn) == []


def test_merging_one_needs_the_domains_and_commands_it_names():
    from provisa.core.env_merge import requirements

    needs = requirements("agents/sales_desk.yaml", dict(DESK), {})
    assert {n.split("/")[0] for n in needs} >= {"sales", "finance"}
    assert any("of_sales" in n for n in needs)


# --- importing one --------------------------------------------------------------------------------


async def test_a_configuration_that_changes_one_asks_agent_rw_in_its_domain(org):
    from provisa.core.config_loader import parse_config_dict

    config = parse_config_dict(_config())
    async with org.acquire() as conn:
        for role_id in ("table_editor", "finance_steward"):
            with pytest.raises(ApiError) as refused:
                await agents_admin.require_agents_importable(conn, _request(role_id), config)
            assert refused.value.status_code == 403
        await agents_admin.require_agents_importable(conn, _request("sales_steward"), config)
    await _save("sales_steward", commands=[])
    async with org.acquire() as conn:
        # The agent stands as it is stated, and its tag does not.
        for role_id in ("table_editor", "finance_steward"):
            with pytest.raises(ApiError) as refused:
                await agents_admin.require_agents_importable(conn, _request(role_id), config)
            assert refused.value.status_code == 403
        await conn.execute_core(insert(tags).values(id="reviewed", applies_to=["agent"]))
        await tag_repo.assign(conn, config.tag_assignments[0])
        # Stated as they stand, they change nothing.
        await agents_admin.require_agents_importable(conn, _request("table_editor"), config)
        config.tag_assignments[0].reason = "Read by its owners."
        with pytest.raises(ApiError):
            await agents_admin.require_agents_importable(conn, _request("table_editor"), config)


def _acts_as(serving, monkeypatch, role_id: str) -> None:
    """The configuration's caller acts as ``role_id``."""
    serving.roles = {
        k: {"id": k, **v, "own_domain_access": v["domain_access"]} for k, v in ROLES.items()
    }
    monkeypatch.setattr(apply_tests, "_request", lambda body=b"", user="ada": _uploading(body))

    def _uploading(body: bytes) -> Any:
        async def _body() -> bytes:
            return body

        return types.SimpleNamespace(body=_body, state=_request(role_id).state)


@pytest.mark.parametrize("door", [apply_tests._put, apply_tests._import], ids=["put", "import"])
async def test_applying_one_without_the_right_is_refused_and_saves_nothing(
    runtime,  # noqa: F811
    db,  # noqa: F811
    monkeypatch,
    tmp_path,
    door,
):
    _acts_as(runtime, monkeypatch, "finance_steward")
    with pytest.raises(ApiError) as refused:
        await door(yaml.dump(_config()), monkeypatch, tmp_path)
    assert refused.value.status_code == 403
    assert not (tmp_path / "provisa.yaml").exists()
    async with db.acquire() as conn:
        assert await agent_repo.list_all(conn) == []
    _acts_as(runtime, monkeypatch, "steward")
    await door(yaml.dump(_config()), monkeypatch, tmp_path)
    async with db.acquire() as conn:
        assert [a["name"] for a in await agent_repo.list_all(conn)] == ["sales_desk"]


@pytest.mark.parametrize("door", [apply_tests._put, apply_tests._import], ids=["put", "import"])
async def test_a_file_of_its_tags_alone_asks_the_right_in_its_domain(
    runtime,  # noqa: F811
    db,  # noqa: F811
    monkeypatch,
    tmp_path,
    door,
):
    async def _tagged() -> list[str]:
        async with db.acquire() as conn:
            keys = await conn.execute_core(select(tag_assignments.c.object_key))
            return [k for (k,) in keys.fetchall()]

    _acts_as(runtime, monkeypatch, "steward")
    await door(yaml.dump({**_config(), "tag_assignments": []}), monkeypatch, tmp_path)
    tagging = yaml.dump({**_config(), "agents": []})
    _acts_as(runtime, monkeypatch, "finance_steward")
    with pytest.raises(ApiError) as refused:
        await door(tagging, monkeypatch, tmp_path)
    assert refused.value.status_code == 403
    assert await _tagged() == []
    _acts_as(runtime, monkeypatch, "sales_steward")
    await door(tagging, monkeypatch, tmp_path)
    assert await _tagged() == ["agent:sales_desk"]


async def test_an_upload_whose_agent_is_not_one_is_answered_and_writes_nothing(
    runtime,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    _acts_as(runtime, monkeypatch, "steward")
    raw = _config()
    raw["agents"][0]["roles"] = []
    with pytest.raises(RuntimeError, match="roles"):
        await apply_tests._put(yaml.dump(raw), monkeypatch, tmp_path)
    raw = _config()
    raw["agents"][0]["instructions"] = "${env:PROVISA_TEST_NO_SUCH_VARIABLE}"
    with pytest.raises(RuntimeError, match="PROVISA_TEST_NO_SUCH_VARIABLE"):
        await apply_tests._put(yaml.dump(raw), monkeypatch, tmp_path)
    assert not (tmp_path / "provisa.yaml").exists()


async def test_an_import_shows_its_text_before_it_is_saved(
    runtime,  # noqa: F811
    db,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    _acts_as(runtime, monkeypatch, "sales_steward")
    answer = await apply_tests._dry_run(yaml.dump(_config()), monkeypatch, tmp_path)
    [shown] = answer.dry_run.agents
    assert shown.model_dump() == {
        "name": "sales_desk",
        "domain_id": "sales",
        "purpose": None,
        "instructions": "Answer in euros.",
        "update_when": None,
        "skills": [QUARTER_CLOSE],
        "opening_message": "Ask me about sales.",
        "suggested_questions": ["What sold best?"],
        "contract": None,
        "settings": [],
        "layout": [],
    }
    async with db.acquire() as conn:
        assert (await conn.execute_core(select(agents.c.name))).fetchall() == []
        assert "sales" not in {
            r[0] for r in (await conn.execute_core(select(domains.c.id))).fetchall()
        }


# --- fixing the plan (REQ-2479) -------------------------------------------------------------------


def _answered(sql: str, text: str) -> list[dict[str, Any]]:
    """A run of sales_desk that answered: one statement, then the results it gave."""
    returned = '{"rows": [{"region": "north", "total": 1}], "total_rows": 1, "truncated": false}'
    update = {"shows": "s", "changed": "c", "results": {"sales": 1, "summary": text}}
    return [
        {"role": "user", "content": "How is the north?"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t1", "name": "run_sql", "input": {"sql": sql}}],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": f"Step 1\n{returned}"}
            ],
        },
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "u", "name": "update_results", "input": update}],
        },
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u", "content": "ok"}]},
    ]


async def test_fixing_the_plan_shows_the_steps_of_a_run_and_keeps_nothing(org):
    contract = {
        "ask": [{"name": "region", "type": "text", "required": True}],
        "results": [{"name": "sales", "type": "rows"}, {"name": "summary", "type": "text"}],
    }
    await _save("sales_steward", contract=contract)
    body = agents_admin.FixPlanBody(
        messages=_answered("SELECT total FROM orders WHERE region = 'north'", "In north."),
        asked={"region": "north"},
    )
    shown = await agents_admin.fix_plan(_request("sales_steward"), "sales_desk", body)
    assert shown["plan"] == [
        {
            "name": "sales",
            "does": "query",
            "sql": "SELECT total FROM orders WHERE region = $1",
            "params": [{"ask": "region"}],
            "limit": None,
            "offset": None,
            "gives": "sales",
        },
        {"name": "summary", "does": "text", "text": "In ${region}.", "gives": "summary"},
    ]
    assert shown["notes"] == []
    held = await _held(org)
    assert held is not None and held["plan"] == [{"name": "answer", "does": "model"}]
    with pytest.raises(ApiError) as refused:
        await agents_admin.fix_plan(_request("finance_steward"), "sales_desk", body)
    _as_absent(refused, "sales_desk")
    gave_none = agents_admin.FixPlanBody(messages=body.messages[:3], asked={"region": "north"})
    with pytest.raises(ApiError) as unfixed:
        await agents_admin.fix_plan(_request("sales_steward"), "sales_desk", gave_none)
    assert (unfixed.value.status_code, unfixed.value.code) == (422, "agents.plan_not_fixed")
