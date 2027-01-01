# Copyright (c) 2026 Kenneth Stott
# Canary: 4c1f0b7e-52d9-4a86-9e3b-d7a08c65f213
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Using an agent takes an entitlement to it (REQ-2465, REQ-2219).

Agents are a kind an entitlement list names, beside commands: ``domain.agent``, ``domain.*`` or
``*``. The roles an agent is granted to are the ceiling and a person's ``agents`` list selects
within them: no list is what the role is granted, an empty one none. To chat with an agent a person
holds the chat right and is entitled to it; its MCP address asks for the entitlement alone. An
agent a person is not entitled to is in none of their lists or catalogs.
"""

# Requirements: REQ-2465, REQ-2219, REQ-2469

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import insert, select, text

from provisa.api import app as appmod
from provisa.api._meta_views import _META_TABLE_VIEWS, _OPS_REPORT_VIEWS
from provisa.api.admin import agents_admin, schema_query
from provisa.api.errors import ApiError
from provisa.auth.models import AuthIdentity
from provisa.compiler.entitlement_rule import narrow_governance
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.compiler.stage2 import build_governance_context
from provisa.core import config_stamp
from provisa.core.models import Tag, TagAssignment
from provisa.core.repositories import agent as agent_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import agents, domains, roles, user_role_assignments
from provisa.entitlements import access_review, pending, runtime, store
from provisa.entitlements.effective import capability_views, preview_expiry
from provisa.entitlements.index import KIND_ORDER, SEMANTIC_LISTS, names_tree
from provisa.security.meta_role import meta_role_id
from provisa.security.rights import META_DOMAIN_ID, OPS_DOMAIN_ID
from tests.unit.test_entitlement_lists import _ctx
from tests.unit.test_entitlements_api import _set, api  # noqa: F401

LISTS = "/admin/entitlements/lists"
#: name -> (domain, the roles granted its use)
AGENTS = {
    "refund_desk": ("sales", ["viewer"]),
    "sales_desk": ("sales", ["viewer"]),
    "tax_desk": ("finance", ["viewer"]),
    "vault": ("hr", ["chatter"]),
}
VIEWERS = ["refund_desk", "sales_desk", "tax_desk"]
OWN = {"domain_access": ["*"], "own_domain_access": ["*"], "default_entitlements": {}}


@pytest.fixture
async def org(api, monkeypatch):  # noqa: F811
    """The entitlement tests' org, with the agents above granted to viewer (and so to analyst,
    which inherits from it), and to chatter, which holds the chat right."""
    state = api.state
    state.roles["chatter"] = {"id": "chatter", "capabilities": ["chat"], **OWN}
    state.role_chains["chatter"] = ["chatter"]
    for role_id, role in state.roles.items():
        role["id"] = role_id
    state.meta_roles = {}
    state.meta_qualifiers = {}
    state.tracked_functions = {}
    state.tracked_webhooks = {}
    async with api.db.acquire() as conn:
        for domain in ("sales", "finance", "hr"):
            await conn.execute_core(insert(domains).values(id=domain))
        for name, (domain, granted_to) in AGENTS.items():
            await conn.execute_core(
                insert(agents).values(name=name, domain_id=domain, roles=granted_to, chat_page=True)
            )
        state.agent_refs = await agent_repo.refs(conn)
    return api


def _identity(user: str, role: str, claims: dict | None = None) -> AuthIdentity:
    identity = AuthIdentity(
        user_id=user, email=None, display_name=None, roles=[role], raw_claims=claims or {}
    )
    identity.acting_roles = [role]
    identity.entitlements_claim = "ent"
    return identity


def _request(identity: AuthIdentity) -> Any:
    [role] = identity.acting_roles
    return SimpleNamespace(
        headers={},
        state=SimpleNamespace(identity=identity, active_org_id="acme", role=role),
    )


async def _hold(org_, ids: list[str], *, user="alice", role="viewer", kind="agents", **over):
    answer = await org_.client.put(
        LISTS, json=_set(principal=user, role=role, kind=kind, ids=ids, **over)
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _offered(user="alice", role="viewer", claims: dict | None = None) -> list[str]:
    """The organization's agents listed to them, each also read by its name and every other refused
    by it. (The one Provisa ships is test_agents_ask_your_data.py's.)"""
    identity = _identity(user, role, claims)
    request = _request(identity)
    with runtime.entitlements_scope(identity):
        offers = (await agents_admin.list_agents(request))["agents"]
        listed = [a["name"] for a in offers if not a["shipped"]]
        for name in AGENTS:
            if name in listed:
                assert (await agents_admin.get_agent(request, name))["name"] == name
                continue
            with pytest.raises(ApiError) as refused:
                await agents_admin.get_agent(request, name)
            assert (refused.value.status_code, refused.value.code) == (404, "agents.not_found")
            assert name in str(refused.value.detail)
    return listed


# --- what a list selects --------------------------------------------------------------------------


async def test_no_list_is_what_the_role_is_granted_and_an_empty_one_none(org):
    assert await _offered() == VIEWERS
    await _hold(org, [])
    assert await _offered() == []
    assert await _offered("bob") == VIEWERS


@pytest.mark.parametrize(
    ("ids", "reached"),
    [
        (["sales.sales_desk"], ["sales_desk"]),
        (["Sales.Sales_Desk"], ["sales_desk"]),
        (["sales.*"], ["refund_desk", "sales_desk"]),
        (["*"], VIEWERS),
        (["finance.sales_desk"], []),
        # The role is the ceiling: naming an agent it is not granted gives nothing.
        (["hr.vault", "sales.sales_desk"], ["sales_desk"]),
        (["hr.*"], []),
    ],
)
async def test_a_list_selects_within_what_the_role_is_granted(org, ids, reached):
    await _hold(org, ids)
    assert await _offered() == reached


async def test_a_domains_list_narrows_the_agents_beneath_it(org):
    await _hold(org, ["finance"], kind="domains")
    assert await _offered() == ["tax_desk"]


async def test_the_roles_default_the_persons_list_and_the_providers_rank_as_for_every_kind(org):
    org.state.roles["viewer"]["default_entitlements"] = {"agents": ["finance.*"]}
    assert await _offered() == ["tax_desk"]
    await _hold(org, ["sales.sales_desk"])
    assert await _offered() == ["sales_desk"]
    sent = {"ent": {"viewer": {"agents": ["sales.refund_desk"]}}}
    assert await _offered(claims=sent) == ["refund_desk"]


async def test_a_role_that_inherits_from_a_granted_one_has_its_own_lists(org):
    assert await _offered("ana", "analyst") == VIEWERS
    await _hold(org, ["sales.sales_desk"], user="ana", role="analyst")
    assert await _offered("ana", "analyst") == ["sales_desk"]


async def test_a_role_not_granted_an_agent_does_not_carry_past_the_list_of_one_that_is(org):
    """Acting as viewer and nobody: nobody holds no list, and is granted no agent, so what viewer's
    list leaves out stays out."""
    await _hold(org, ["sales.sales_desk"])
    both = meta_role_id(["nobody", "viewer"])
    state = org.state
    state.roles[both] = {**state.roles["viewer"], "id": both}
    state.meta_roles[both] = ("nobody", "viewer")
    assert await _offered("alice", both) == ["sales_desk"]
    with runtime.entitlements_scope(_identity("alice", both)):
        mask = runtime.request_mask(state, both)
    assert mask is not None
    reached = {
        o.oid for o in mask.index.objects if o.kind == "agent" and mask.covers("agent", o.oid)
    }
    assert reached == {"sales_desk"}


async def test_an_agent_granted_to_a_role_with_no_schema_is_judged_by_the_same_lists(
    org, monkeypatch
):
    monkeypatch.setattr(runtime, "_role_context", lambda _s, r: None if r == "chatter" else _ctx())
    assert await _offered("cora", "chatter") == ["vault"]
    await _hold(org, [], user="cora", role="chatter")
    assert await _offered("cora", "chatter") == []


async def test_who_may_use_an_agent_cannot_be_asked_for_no_person(org):
    with pytest.raises(RuntimeError, match="no person"):
        await agents_admin.list_agents(_request(_identity("alice", "viewer")))


# --- when it ends ---------------------------------------------------------------------------------


@pytest.mark.parametrize("capability", ["use", "*"])
async def test_a_passed_expiry_ends_what_it_names(org, capability):
    now = datetime.now(UTC)
    async with org.db.acquire() as conn:
        for ends_at, name in ((-1, "sales.sales_desk"), (1, "sales.refund_desk")):
            await store.add_expiry(
                conn,
                "alice",
                "viewer",
                now + timedelta(days=ends_at),
                {capability: [name]},
                set_by="ops",
                reason="r",
            )
        org.state.held_entitlements = await store.load_held(conn)
    assert await _offered() == ["refund_desk", "tax_desk"]


# --- when it is deleted ---------------------------------------------------------------------------


async def _delete_and_make_again(org_, name: str = "sales_desk") -> None:
    async with org_.db.acquire() as conn:
        made = await agent_repo.get(conn, name)
        async with conn.transaction():
            assert await agent_repo.delete(conn, name)
        await conn.execute_core(insert(agents).values(**made))
        org_.state.held_entitlements = await store.load_held(conn)


@pytest.mark.parametrize(
    ("ids", "kept", "reached"),
    [
        (["sales.sales_desk"], (), []),
        (["Sales.Sales_Desk", "sales.refund_desk"], ("sales.refund_desk",), ["refund_desk"]),
        # Written before it moved here.
        (["finance.sales_desk", "finance.tax_desk"], ("finance.tax_desk",), ["tax_desk"]),
        (["*.sales_desk"], (), []),
        # What names more than the one agent stays.
        (["sales.*"], ("sales.*",), ["refund_desk", "sales_desk"]),
        (["*"], ("*",), VIEWERS),
    ],
)
async def test_an_agent_made_under_a_deleted_ones_name_is_in_nobodys_list(org, ids, kept, reached):
    await _hold(org, ids)
    await _delete_and_make_again(org)
    assert await _offered() == reached
    async with org.db.acquire() as conn:
        assert await store.held_list(conn, "alice", "viewer", "agents") == kept
    # Whoever held no list still holds what the role is granted.
    assert await _offered("bob") == VIEWERS


async def test_a_deleted_agent_leaves_the_expiry_set_with_its_list(org):
    ends_at = datetime.now(UTC) + timedelta(days=3)
    both = ["sales.sales_desk", "sales.refund_desk"]
    await _hold(org, both, expires_at=ends_at.isoformat())
    await _hold(org, ["sales.sales_desk"], user="bob", expires_at=ends_at.isoformat())
    await _delete_and_make_again(org)
    held = org.state.held_entitlements
    [rule] = held["alice"].expiries
    assert (rule.ends_at, rule.ends) == (ends_at, {"*": ("sales.refund_desk",)})
    assert held["bob"].expiries == ()


async def test_a_deleted_agent_leaves_the_grants_that_wait_for_a_sign_in(org):
    ends_at = datetime.now(UTC) + timedelta(days=3)
    waiting = {
        "one@example.com": ["sales.sales_desk"],
        "two@example.com": ["sales.sales_desk", "sales.refund_desk"],
    }
    async with org.db.acquire() as conn:
        for email, ids in waiting.items():
            await pending.set_pending(
                conn, email, "viewer", "agents", ids, expires_at=ends_at, set_by="ops", reason="r"
            )
    await _delete_and_make_again(org)
    async with org.db.acquire() as conn:
        for user, email in (("una", "one@example.com"), ("dos", "two@example.com")):
            async with conn.transaction():
                await pending.attach(conn, user, email, {})
        org.state.held_entitlements = await store.load_held(conn)
    assert await _offered("una") == []
    assert await _offered("dos") == ["refund_desk"]
    [rule] = org.state.held_entitlements["dos"].expiries
    assert rule.ends == {"*": ("sales.refund_desk",)}


async def test_a_deleted_agent_leaves_a_roles_default_list(org):
    async def _default() -> Any:
        async with org.db.acquire() as conn:
            stated = await conn.execute_core(
                select(roles.c.default_entitlements).where(roles.c.id == "viewers")
            )
            return stated.scalar_one()

    given = {"agents": ["sales.sales_desk"], "domains": ["sales"]}
    async with org.db.acquire() as conn:
        await conn.execute_core(
            insert(roles).values(id="viewers", description="v", default_entitlements=given)
        )
    await _delete_and_make_again(org)
    assert await _default() == {"agents": [], "domains": ["sales"]}


# --- set with an expiry ---------------------------------------------------------------------------


async def test_a_list_is_set_with_an_expiry_and_the_preview_says_what_it_ends(org):
    ends_at = datetime.now(UTC) + timedelta(days=3)
    await _hold(org, ["sales.sales_desk"], expires_at=ends_at.isoformat())
    [rule] = org.state.held_entitlements["alice"].expiries
    assert rule.list_kind == "agents"
    shown = preview_expiry(org.state, "bob", "viewer", ends_at, {"use": ["sales"]})
    assert shown.removes == {"use": ("sales.refund_desk", "sales.sales_desk")}


# --- the chat right and the entitlement -----------------------------------------------------------


async def _chats(user: str, role: str, name: str) -> str:
    identity = _identity(user, role)
    with runtime.entitlements_scope(identity):
        return (await agents_admin.agent_to_chat_with(_request(identity), name)).name


async def _uses(user: str, role: str, name: str) -> str:
    with runtime.entitlements_scope(_identity(user, role)):
        return (await agents_admin.agent_to_use(role, name))["name"]


async def test_chat_asks_the_right_and_the_entitlement_and_the_address_the_entitlement_alone(org):
    assert await _chats("cora", "chatter", "vault") == "vault"
    assert await _uses("cora", "chatter", "vault") == "vault"

    # The entitlement without the chat right.
    assert await _uses("alice", "viewer", "sales_desk") == "sales_desk"
    with pytest.raises(ApiError) as no_right:
        await _chats("alice", "viewer", "sales_desk")
    assert no_right.value.status_code == 403
    assert "'chat'" in str(no_right.value.detail)

    # The chat right without the entitlement: by the list, and by the role's grant.
    await _hold(org, ["hr.other"], user="cora", role="chatter")
    for name in ("vault", "sales_desk"):
        for asked in (_chats("cora", "chatter", name), _uses("cora", "chatter", name)):
            with pytest.raises(ApiError) as not_entitled:
                await asked
            assert not_entitled.value.code == "agents.not_found"
            assert name in str(not_entitled.value.detail)


# --- the catalogs ---------------------------------------------------------------------------------


async def test_the_catalog_names_an_agent_only_to_a_person_entitled_to_it(org, monkeypatch):
    monkeypatch.setattr(
        schema_query, "catalog_scope", lambda _info: SimpleNamespace(whole=False, role="viewer")
    )
    await _hold(org, ["sales.sales_desk"])

    def seen(role: str) -> list[str]:
        identity = _identity("alice", role)
        info: Any = SimpleNamespace(context={"request": _request(identity)})
        with runtime.entitlements_scope(identity):
            return [
                name
                for name, (domain, granted_to) in AGENTS.items()
                if schema_query._sees_agent(info, _row(name, domain, granted_to))
            ]

    assert seen("viewer") == ["sales_desk"]
    # Defining agents in a domain names them to their owner, entitled to use them or not.
    org.state.roles["viewer"]["capabilities"] = ["agent_rw"]
    org.state.roles["viewer"]["domain_access"] = ["finance"]
    assert seen("viewer") == ["sales_desk", "tax_desk"]


def _row(name: str, domain: str, granted_to: list[str]) -> dict[str, Any]:
    return {"name": name, "domain_id": domain, "roles": granted_to}


class _NoRules:
    rules: dict = {}
    write_rules: dict = {}


async def test_a_save_and_a_delete_serve_the_lists_the_agents_as_stored(org, monkeypatch):
    """The flags and the names tree read the model's agents, so a save that adds one builds it."""
    asked: list[bool] = []

    async def _rebuild(*, if_stale: bool) -> bool:
        asked.append(if_stale)
        return False

    monkeypatch.setattr(appmod, "_rebuild_schemas", _rebuild)
    org.state.roles["viewer"]["capabilities"] = ["agent_rw"]
    request = _request(_identity("alice", "viewer"))
    body = agents_admin.AgentBody(domain_id="sales", roles=["viewer"])
    await agents_admin.save_definition(request, "new_desk", body)
    assert asked == [True]
    await agents_admin.delete_definition(request, "new_desk")
    assert asked == [True, True]


async def _narrowed(org_, relation: str, domain: str, role: dict) -> tuple[Any, Any]:
    """The row rule of ``relation``, the role's own and alice's."""
    with runtime.entitlements_scope(_identity("alice", "viewer")):
        mask = runtime.request_mask(org_.state, "viewer")
    ctx = CompilationContext()
    ctx.tables[relation] = TableMeta(
        table_id=90,
        # An ops table's field carries its schema's prefix.
        field_name=f"op_{relation}" if domain == OPS_DOMAIN_ID else relation,
        type_name=relation,
        source_id="provisa-admin",
        catalog_name="main",
        schema_name="public",
        table_name=relation,
        domain_id=domain,
    )
    whole = build_governance_context("viewer", _NoRules(), {}, ctx, [], role)
    before = whole.rls_rules[90].sql()
    narrowed = narrow_governance(dataclasses.replace(whole), mask).rls_rules[90]
    assert whole.rls_rules[90].sql() == before  # the role's own rules are not the person's
    return whole.rls_rules[90], narrowed


@pytest.fixture
async def tagged(org):
    """The org's agents and domains tagged and a document, with the relations made as served."""
    async with org.db.acquire() as conn:
        for name in ("derived_tags", "effective_column_tags", "tag_instances"):
            await conn.execute_core(text(_META_TABLE_VIEWS[name]))
        await conn.execute_core(text(_OPS_REPORT_VIEWS["tags_report"]))
        for name in (
            "tag_citations",
            "policy_coverage",
            "tag_objects",
            "tag_assignments",
            "tag_expiry",
        ):
            await conn.execute_core(text(_META_TABLE_VIEWS[name]))
        on = ["agent", "domain"]
        await tag_repo.upsert(conn, Tag(id="reviewed", description="Reviewed.", applies_to=on))
        for name in AGENTS:
            await tag_repo.assign(
                conn,
                TagAssignment(
                    tag_id="reviewed", expires_on="2999-01-01", object_type="agent", agent_name=name
                ),
            )
        await tag_repo.assign(
            conn,
            TagAssignment(
                tag_id="reviewed", expires_on="2999-01-01", object_type="domain", domain_id="sales"
            ),
        )
    return org


async def _keys(db, relation: str, rule: Any) -> set[str]:
    async with db.acquire() as conn:
        read = await conn.execute_core(
            text(f"SELECT object_key FROM {relation} WHERE {rule.sql(dialect='postgres')}")
        )
        return {r[0] for r in read.fetchall()}


@pytest.mark.parametrize(
    ("relation", "domain"),
    [
        ("tag_instances", META_DOMAIN_ID),
        ("tags_report", OPS_DOMAIN_ID),
        ("tag_assignments_meta", META_DOMAIN_ID),
        ("tag_expiry", META_DOMAIN_ID),
    ],
)
@pytest.mark.parametrize(
    ("ids", "capabilities", "domain_access", "named"),
    [
        (["sales.sales_desk"], [], ["*"], {"sales_desk"}),
        ([], [], ["*"], set()),
        # Whoever defines agents reads those of the domains they define them in.
        (["sales.sales_desk"], ["agent_rw"], ["sales", "finance"], set(VIEWERS)),
        (["sales.sales_desk"], ["agent_rw"], ["*"], set(AGENTS)),
    ],
)
async def test_the_tag_relations_leave_out_the_agents_a_person_is_not_entitled_to(
    tagged, relation, domain, ids, capabilities, domain_access, named
):
    await _hold(tagged, ids)
    role = {
        "id": "viewer",
        "capabilities": capabilities,
        "domain_access": domain_access,
        "acting_chain": ["viewer"],
    }
    _whole, rule = await _narrowed(tagged, relation, domain, role)
    read = await _keys(tagged.db, relation, rule)
    assert {k for k in read if k.startswith("agent:")} == {f"agent:{n}" for n in named}
    assert "domain:sales" in read


async def test_an_agent_the_model_does_not_hold_yet_is_left_out(tagged):
    await _hold(tagged, ["sales.sales_desk"])
    tagged.state.agent_refs = tuple(r for r in tagged.state.agent_refs if r[0] != "tax_desk")
    role = {
        "id": "viewer",
        "capabilities": [],
        "domain_access": ["*"],
        "acting_chain": ["viewer"],
    }
    whole, rule = await _narrowed(tagged, "tags_report", OPS_DOMAIN_ID, role)
    assert "agent:tax_desk" in await _keys(tagged.db, "tags_report", whole)
    assert "agent:tax_desk" not in await _keys(tagged.db, "tags_report", rule)


@pytest.mark.parametrize("relation", ["tag_citations", "policy_coverage"])
async def test_a_library_relation_holds_what_the_rule_reads(tagged, relation):
    await _hold(tagged, ["sales.sales_desk"])
    role = {
        "id": "viewer",
        "capabilities": ["agent_rw"],
        "domain_access": ["finance"],
        "acting_chain": ["viewer"],
    }
    whole, rule = await _narrowed(tagged, relation, META_DOMAIN_ID, role)
    assert rule.sql() != whole.sql()
    await _keys(tagged.db, relation, rule)


# --- the forms, the effective access and the review -----------------------------------------------


async def test_agents_are_a_kind_beside_commands_in_the_forms_and_the_names_tree(org):
    assert KIND_ORDER.index("agents") > KIND_ORDER.index("commands")
    assert "agents" in SEMANTIC_LISTS
    org.state.agent_refs = (*org.state.agent_refs, ("oracle", "legal", ("viewer",)))
    answer = (await org.client.get("/admin/entitlements/kinds")).json()
    assert {"kind": "agents", "semantic": True, "tree_depth": None} in answer["kinds"]
    assert answer["capability_scopes"]["use"] == "agents"
    # As a command does, an agent puts its domain in the tree.
    assert "legal" in [n["id"] for n in answer["names"]]


async def test_the_names_tree_offers_no_agent_as_a_table(org):
    from provisa.entitlements.effective import model_index

    index = model_index(org.state)
    assert index is not None
    [sales] = [n for n in names_tree(index) if n.id == "sales"]
    assert "sales.sales_desk" not in [c.id for c in sales.children]


async def test_a_name_that_is_no_agent_is_flagged_and_the_kind_is_never_unused(org):
    view = await _hold(org, ["sales.sales_desk", "sales.no_such", "hr.*"])
    assert [(f["code"], f["identifier"]) for f in view["findings"]] == [
        ("unknown_identifier", "sales.no_such")
    ]
    org.state.roles["chatter"]["domain_access"] = []
    assert (await _hold(org, ["hr.vault"], user="cora", role="chatter"))["findings"] == []


async def test_effective_access_says_which_agents_a_person_may_use(org):
    await _hold(org, ["sales.*"])
    held = org.state.held_entitlements["alice"]
    views = capability_views(org.state, "alice", ["viewer"], held, datetime.now(UTC))
    [use] = [v for v in views if v.capability == "use"]
    assert (use.kind, use.identifiers) == ("agents", ("sales.refund_desk", "sales.sales_desk"))
    assert [o.lists for o in use.origins] == [{"agents": "provisa"}]


async def test_an_access_review_shows_the_agents_a_grant_lists(org):
    await _hold(org, ["sales.sales_desk"])
    async with org.db.acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(user_id="alice", role_id="viewer", domain_id="*")
        )
        review = await access_review.start(conn, "ops", await store.load_held(conn))
        [row] = await access_review.rows_of(conn, review)
    assert row["entitlements"] == [
        {"kind": "agents", "capability": None, "identifiers": ["sales.sales_desk"]}
    ]


def test_a_change_of_an_agents_domain_or_roles_rebuilds_the_model_lists_are_read_against():
    """The index holds each agent's domain and the roles granted it, on every worker."""
    unread = config_stamp.NOT_READ_BY_THE_BUILD["agents"]
    assert not {"domain_id", "roles"} & set(unread)
    assert "instructions" in unread
