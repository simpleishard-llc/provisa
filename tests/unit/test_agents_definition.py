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
"""

# Requirements: REQ-2465

from __future__ import annotations

import types
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import delete, insert, select

import provisa.api.app as appmod
from provisa.api.admin import agents_admin, schema_mutation
from provisa.api.admin.schema_query import Query
from provisa.api.admin.types import TagAssignmentInput
from provisa.api.errors import ApiError
from provisa.core.builtin_commands import shipped_kinds
from provisa.core.models import Agent, TagAssignment
from provisa.core.repositories import agent as agent_repo
from provisa.core.repositories import integrity
from provisa.core.repositories import tag as tag_repo
from provisa.core.repositories.integrity import ObjectRef
from provisa.core.schema_org import agents, domains, roles, tag_assignments, tags, tracked_webhooks
from tests.unit import test_apply_writes_org_naming as apply_tests
from tests.unit.test_admin_deletes_need_the_domain import plane  # noqa: F401
from tests.unit.test_apply_writes_org_naming import db, runtime  # noqa: F401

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
}
DESK: dict[str, Any] = {
    "domain_id": "sales",
    "other_domains": ["finance"],
    "roles": ["seller"],
    "commands": ["of_sales", "of_finance"],
    "instructions": "Answer in euros.",
    "skills": ["quarter_close"],
    "opening_message": "Ask me about sales.",
    "suggested_questions": ["What sold best?"],
    "chat_page": True,
}


def _request(role_id: str) -> Any:
    identity = types.SimpleNamespace(user_id="u1", roles=[role_id], acting_roles=[role_id])
    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id)
    )


def _info(role_id: str) -> Any:
    return types.SimpleNamespace(context={"request": _request(role_id)})


def _command(name: str, domain_id: str) -> dict[str, Any]:
    return {"name": name, "domain_id": domain_id, "visible_to": ["seller", "outsider"]}


@pytest.fixture
async def org(plane, monkeypatch):  # noqa: F811
    """The plane's sales and finance domains and their commands, and the roles above."""

    async def _refresh() -> None:
        return None

    monkeypatch.setattr(schema_mutation, "_refresh_config_tags", _refresh)
    monkeypatch.setattr(
        appmod.state,
        "roles",
        {k: {"id": k, **v, "own_domain_access": v["domain_access"]} for k, v in ROLES.items()},
        raising=False,
    )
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
        for role_id in ROLES:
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
    }


@pytest.mark.parametrize(
    "wrong",
    [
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


async def test_moving_one_asks_the_right_in_both_domains(org):
    await _save("sales_steward")
    for role_id in ("sales_steward", "finance_steward"):
        with pytest.raises(ApiError) as refused:
            await _save(role_id, domain_id="finance", other_domains=[])
        assert refused.value.status_code == 403
    await _save("steward", domain_id="finance", other_domains=[])
    held = await _held(org)
    assert held is not None and held["domain_id"] == "finance"


async def test_deleting_one_asks_the_right_in_its_domain(org):
    await _save("sales_steward")
    with pytest.raises(ApiError) as refused:
        await agents_admin.delete_definition(_request("finance_steward"), "sales_desk")
    assert refused.value.status_code == 403
    assert await _held(org) is not None
    await agents_admin.delete_definition(_request("sales_steward"), "sales_desk")
    assert await _held(org) is None


async def test_definitions_are_read_by_the_stewards_of_their_domain(org):
    await _save("sales_steward")
    for role_id, names in (("sales_steward", ["sales_desk"]), ("finance_steward", [])):
        listed = await agents_admin.list_definitions(_request(role_id))
        assert [a["name"] for a in listed["agents"]] == names
    for role_id in ("finance_steward", "seller"):
        with pytest.raises(ApiError) as refused:
            await agents_admin.get_definition(_request(role_id), "sales_desk")
        assert refused.value.status_code == 403


# --- who is offered it, and what ------------------------------------------------------------------


async def test_a_role_not_granted_it_does_not_see_it_and_is_refused_its_address(org):
    await _save("sales_steward")
    for role_id in ("outsider", "sales_steward"):
        assert await agents_admin.list_agents(_request(role_id)) == {"agents": []}
        with pytest.raises(ApiError) as ungranted:
            await agents_admin.get_agent(_request(role_id), "sales_desk")
        with pytest.raises(ApiError) as absent:
            await agents_admin.get_agent(_request(role_id), "no_such")
        assert (ungranted.value.status_code, ungranted.value.code) == (404, "agents.not_found")
        assert absent.value.code == ungranted.value.code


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
    assert (await agents_admin.list_agents(_request("seller")))["agents"] == [offer]


async def test_a_role_that_inherits_from_a_granted_one_is_offered_it(org):
    await _save("sales_steward")
    [offer] = (await agents_admin.list_agents(_request("junior")))["agents"]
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
    from provisa.core.env_project import project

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
    from provisa.core.env_deploy import deploy_tree
    from provisa.core.env_project import project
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
    for tree, agent, tagged in (
        (before, None, []),
        (promoted, held, ["agent:sales_desk"]),
        (before, None, []),
    ):
        await deploy_tree(target, "default", None, tree, ref="test")
        async with target.acquire() as conn:
            assert await agent_repo.get(conn, "sales_desk") == agent
            keys = await conn.execute_core(select(tag_assignments.c.object_key))
            assert [k for (k,) in keys.fetchall()] == tagged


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
        # Stated as it stands, it changes nothing.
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
        "instructions": "Answer in euros.",
        "skills": ["quarter_close"],
        "opening_message": "Ask me about sales.",
        "suggested_questions": ["What sold best?"],
    }
    async with db.acquire() as conn:
        assert (await conn.execute_core(select(agents.c.name))).fetchall() == []
        assert "sales" not in {
            r[0] for r in (await conn.execute_core(select(domains.c.id))).fetchall()
        }
