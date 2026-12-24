# Copyright (c) 2026 Kenneth Stott
# Canary: 9e4a1c7b-3d52-4f86-a0e9-6b18c2d4f735
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A governance right is exercised only in the domains of the roles that carry it (REQ-1944).

The standard data_steward role holds the governance rights and nothing operational. Every edit
those rights allow -- a row rule, a column grant, a mask, a sensitive tag, a fake on a sensitive
column, a data product, a command's reclassification -- is checked against the domain of what it
changes, and refused naming the domain when the steward's role does not reach it. A role is only a
collection of rights within domains: the same rights under another name behave identically.
"""

# Requirements: REQ-1944, REQ-1943, REQ-1531, REQ-870

from __future__ import annotations

import types
from typing import Any

import pytest
import strawberry
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import actions_router, roles_router, schema_mutation
from provisa.api.errors import ApiError
from provisa.core.database import Database
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.core.schema_org import (
    data_products,
    domains,
    roles,
    sources,
    tag_assignments,
    tags,
    tracked_functions,
)
from tests.unit.gate_identity import serve_every_column

# The rights the role under test carries: the seeded steward's and, as an org admin may give a
# steward (REQ-2188), data_product_rw.
STEWARD_RIGHTS = [
    "command_execution",  # REQ-870, through analyst
    "dq_read",  # REQ-2155 (amended 2026-11-20), through analyst
    "environment_switch",  # REQ-2155 (amended 2026-11-20), through viewer
    "catalog_read",
    "access_config",
    "column_grant",
    "masking_config",
    "sensitive_data",
    "glossary_read",
    "glossary_rw",
    "data_product_read",
    "data_product_rw",
    "usage",
    "query_development",
    "full_results",
    "view_governance",
    "create_relationship",  # REQ-2155: meaning plus access -- relationships are meaning
]


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which ones a caller may read is REQ-2152's own tests."""
    serve_every_column(monkeypatch)


def _roles(steward_id: str) -> dict[str, dict]:
    return {
        # The steward under test: the seeded rights, copied to sales.
        steward_id: {
            "id": steward_id,
            "description": "Test role.",
            "capabilities": STEWARD_RIGHTS,
            "domain_access": ["sales"],
        },
        # The seeded reach: every domain.
        "steward_everywhere": {
            "id": "steward_everywhere",
            "description": "Test role.",
            "capabilities": STEWARD_RIGHTS,
            "domain_access": ["*"],
        },
        # A read-only role in finance: holding it beside the steward reaches finance for reading,
        # never for governing (the rights are paired with the domains of the roles carrying them).
        "finance_reader": {
            "id": "finance_reader",
            "description": "Test role.",
            "capabilities": ["usage", "query_development"],
            "domain_access": ["finance"],
        },
        # A table editor reaching every domain but holding no governance right.
        "editor": {
            "id": "editor",
            "description": "Test role.",
            "capabilities": ["table_registration"],
            "domain_access": ["*"],
        },
        "admin_sales": {
            "id": "admin_sales",
            "description": "Test role.",
            "capabilities": ["user_management"],
            "domain_access": ["sales"],
        },
    }


# The seeded role id and another name with the same rights and domains: identical behaviour.
STEWARD_IDS = ["data_steward", "governance_lead"]


@pytest.fixture(params=STEWARD_IDS)
async def plane(request, monkeypatch, control_plane):
    steward_id = request.param
    db = control_plane.org()
    from provisa.core.models import Column, Table
    from provisa.core.repositories import table as table_repo

    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in ("sales", "finance"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        for table_name, domain_id in (("orders", "sales"), ("invoices", "finance")):
            ids[table_name] = await table_repo.upsert(
                conn,
                Table(
                    source_id="pg",
                    domain_id=domain_id,
                    schema_name="public",
                    table_name=table_name,
                    governance="pre-approved",
                    modeling_role="fact",
                    columns=[
                        Column(name="id", visible_to=[], data_type="varchar"),
                        Column(name="email", visible_to=[], data_type="varchar"),
                        Column(name="amount", visible_to=[], data_type="integer"),
                    ],
                ),
            )
        await conn.execute_core(
            insert(tags).values(id="mnpi", applies_to=["column"], sensitive=True)
        )
        for table_name in ("orders", "invoices"):
            await conn.execute_core(
                insert(tag_assignments).values(
                    tag_id="pii",
                    base_tag_id="pii",
                    object_type="column",
                    table_id=ids[table_name],
                    column_name="email",
                    object_key=f"column:{ids[table_name]}:email",
                )
            )
        for name, domain_id in (("of_sales", "sales"), ("of_finance", "finance")):
            await conn.execute_core(
                insert(tracked_functions).values(name=name, domain_id=domain_id, kind="mutation")
            )
        for role_id, domain_access in (("sales_role", ["sales"]), ("finance_role", ["finance"])):
            await conn.execute_core(
                insert(roles).values(
                    id=role_id, capabilities=["usage"], domain_access=domain_access
                )
            )
    monkeypatch.setattr(appmod.state, "tenant_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "roles", _roles(steward_id), raising=False)
    # REQ-1366: a rule is named at save by the field names the built generation serves (its
    # build inputs: no naming rules, no domain prefix here).
    monkeypatch.setattr(
        appmod.state,
        "role_build_inputs",
        {"naming_rules": [], "domain_prefix": False, "domains": []},
        raising=False,
    )
    from provisa.core.models import ProvisaConfig

    monkeypatch.setattr(
        appmod.state,
        "config",
        ProvisaConfig.model_validate({"sources": [], "domains": [], "tables": [], "roles": []}),
        raising=False,
    )
    from provisa.core import domain_policy

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)

    async def _pool():
        return db

    async def _rebuild() -> None:
        return None

    async def _refresh() -> None:
        return None

    from provisa.api.admin import schema_helpers

    monkeypatch.setattr(schema_mutation, "_get_pool", _pool)
    monkeypatch.setattr(schema_helpers, "_get_pool", _pool)
    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _rebuild)
    monkeypatch.setattr(schema_mutation, "_refresh_config_tags", _refresh)
    monkeypatch.setattr(appmod, "_rebuild_schemas", _rebuild)
    return types.SimpleNamespace(db=db, ids=ids, steward=steward_id)


def _request(*role_ids: str) -> Any:
    identity = types.SimpleNamespace(
        user_id="u1", roles=list(role_ids), acting_roles=list(role_ids)
    )
    # The role the request acts as, as the auth middleware binds it: a set acts as its meta-role.
    from provisa.security.meta_role import meta_role_id

    acting = role_ids[0] if len(role_ids) == 1 else meta_role_id(list(role_ids))
    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=acting)
    )


def _info(*role_ids: str) -> Any:
    return types.SimpleNamespace(context={"request": _request(*role_ids)})


M = schema_mutation.Mutation


# --- the seed ------------------------------------------------------------------------------------


def test_data_steward_holds_the_governance_rights():
    """REQ-1944, REQ-2155: its own and its ancestors' (security_admin, analyst). REQ-2465: a
    domain's stewards own its agents."""
    held = set(STANDARD_ROLE_RIGHTS["data_steward"])
    assert held == (set(STEWARD_RIGHTS) - {"data_product_rw"}) | {"agent_rw"}


def test_data_steward_holds_nothing_operational():
    caps = set(STANDARD_ROLE_RIGHTS["data_steward"])
    for right in (
        "write",
        "source_registration",
        "table_registration",
        "user_management",
        "org_settings",
        "environment_data",
        "org_glossary_rw",
    ):
        assert right not in caps, right


# --- the paired helper ---------------------------------------------------------------------------


def test_a_right_reaches_only_the_domains_of_the_roles_carrying_it(plane):
    from provisa.api.admin.capabilities import right_domain_refusal

    identity = _request(plane.steward, "finance_reader").state.identity
    state = appmod.state
    assert right_domain_refusal(identity, state, "masking_config", {"sales"}) is None
    refusal = right_domain_refusal(identity, state, "masking_config", {"finance"})
    assert refusal is not None and "'finance'" in refusal
    assert "every domain" in (right_domain_refusal(identity, state, "sensitive_data", {"*"}) or "")
    everywhere = _request("steward_everywhere").state.identity
    assert right_domain_refusal(everywhere, state, "sensitive_data", {"*"}) is None


# --- row rules (masking_config) ------------------------------------------------------------------


def _rls(table_id: str) -> Any:
    from provisa.api.admin.types import RLSRuleInput

    return RLSRuleInput(
        table_id=table_id, role_id="sales_role", filter_expr="1 = 1", description="Test rule."
    )


async def test_a_row_rule_in_the_stewards_domain_is_saved(plane):
    result = await M().upsert_rls_rule(_info(plane.steward), _rls("orders"))
    assert result.success is True, result.message


async def test_a_row_rule_outside_the_stewards_domain_is_refused_by_name(plane):
    with pytest.raises(PermissionError, match="'finance'"):
        await M().upsert_rls_rule(_info(plane.steward, "finance_reader"), _rls("invoices"))


@pytest.mark.parametrize(
    ("role_id", "code"), [("", "schema.rls_rule_no_role"), ("ghost", "schema.role_not_found")]
)
async def test_a_row_rule_with_no_role_or_an_unknown_role_is_refused_with_a_message(
    plane, role_id, code
):
    from provisa.api.admin.types import RLSRuleInput

    result = await M().upsert_rls_rule(
        _info(plane.steward),
        RLSRuleInput(
            table_id="orders", role_id=role_id, filter_expr="1 = 1", description="Test rule."
        ),
    )
    assert (result.success, result.code) == (False, code), result.message
    assert result.message


async def test_an_action_row_rule_with_an_unknown_role_is_refused_with_a_message(
    plane, monkeypatch
):
    from provisa.api.admin.types import RLSRuleInput

    action = {"name": "of_sales", "domain_id": "sales", "output_columns": [{"name": "id"}]}
    monkeypatch.setattr(appmod.state, "tracked_functions", {"of_sales": action}, raising=False)
    result = await M().upsert_rls_rule(
        _info(plane.steward),
        RLSRuleInput(
            action_name="of_sales", role_id="ghost", filter_expr="1 = 1", description="Test rule."
        ),
    )
    assert (result.success, result.code, result.params) == (
        False,
        "schema.role_not_found",
        {"role": "ghost"},
    ), result.message


async def test_deleting_a_row_rule_outside_the_stewards_domain_is_refused(plane):
    with pytest.raises(PermissionError, match="'finance'"):
        await M().delete_rls_rule(
            _info(plane.steward), "sales_role", table_id=plane.ids["invoices"]
        )


# --- data products (data_product_rw) -------------------------------------------------------------


def _product(domain_id: str, product_id: str = "p1") -> Any:
    from provisa.api.admin.types import DataProductInput

    return DataProductInput(id=product_id, domain_id=domain_id, name=product_id)


async def _product_ids(db: Database) -> set[str]:
    async with db.acquire() as conn:
        return {r[0] for r in (await conn.execute_core(select(data_products.c.id))).fetchall()}


async def test_a_data_product_in_the_stewards_domain_is_created_and_deleted(plane):
    assert (await M().create_data_product(_info(plane.steward), _product("sales"))).success
    assert (await M().delete_data_product(_info(plane.steward), "p1")).success
    assert await _product_ids(plane.db) == set()


async def test_a_data_product_in_another_domain_is_refused(plane):
    with pytest.raises(PermissionError, match="'finance'"):
        await M().create_data_product(_info(plane.steward), _product("finance"))
    assert await _product_ids(plane.db) == set()


async def test_another_domains_product_can_be_neither_moved_in_nor_deleted(plane):
    assert (await M().create_data_product(_info("steward_everywhere"), _product("finance"))).success
    with pytest.raises(PermissionError, match="'finance'"):
        await M().create_data_product(_info(plane.steward), _product("sales"))
    with pytest.raises(PermissionError, match="'finance'"):
        await M().delete_data_product(_info(plane.steward), "p1")
    assert await _product_ids(plane.db) == {"p1"}


async def test_the_mcp_data_product_tools_are_scoped_alike(plane, monkeypatch):
    from provisa.api.mcp import tools

    # The role's built schema is not what this asks about; its rights and domains are.
    monkeypatch.setattr(tools, "require_role", lambda _role, _state: None)
    request = _request(plane.steward)
    with pytest.raises(ApiError, match="'finance'"):
        await tools.create_data_product(
            appmod.state, plane.steward, request, id="p2", domain_id="finance", name="p2"
        )
    assert (
        await tools.create_data_product(
            appmod.state, plane.steward, request, id="p2", domain_id="sales", name="p2"
        )
    )["id"] == "p2"


# --- sensitive tags (sensitive_data) -------------------------------------------------------------


def _assignment(table_id: int, tag_id: str = "mnpi", column: str = "amount") -> Any:
    from provisa.api.admin.types import TagAssignmentInput

    return TagAssignmentInput(
        tag_id=tag_id, object_type="column", table_id=table_id, column_name=column
    )


async def test_a_sensitive_tag_on_a_column_in_the_stewards_domain_is_assigned(plane):
    result = await M().assign_tag(_info(plane.steward), _assignment(plane.ids["orders"]))
    assert result.success is True, result.message
    result = await M().unassign_tag(_info(plane.steward), _assignment(plane.ids["orders"]))
    assert result.success is True, result.message


async def test_a_sensitive_tag_on_another_domains_column_is_refused(plane):
    with pytest.raises(PermissionError, match="'finance'"):
        await M().assign_tag(_info(plane.steward), _assignment(plane.ids["invoices"]))
    with pytest.raises(PermissionError, match="'finance'"):
        await M().unassign_tag(
            _info(plane.steward), _assignment(plane.ids["invoices"], "pii", "email")
        )


async def test_a_steward_does_not_assign_an_ordinary_tag(plane):
    # Not a sensitive tag: the table editor's act, which the steward does not hold.
    with pytest.raises(PermissionError, match="table_registration"):
        await M().assign_tag(
            _info(plane.steward), _assignment(plane.ids["orders"], "deprecated", "amount")
        )


def _tag(sensitive: bool) -> Any:
    from provisa.api.admin.types import TagInput

    return TagInput(id="mnpi", description="", applies_to=["column"], sensitive=sensitive)


async def test_the_sensitive_option_on_a_tag_needs_every_domain(plane):
    with pytest.raises(PermissionError, match="every domain"):
        await M().update_tag(_info(plane.steward), _tag(False))
    assert (await M().update_tag(_info("steward_everywhere"), _tag(False))).success


# --- column hiding on a table save ---------------------------------------------------------------


async def _input(table_id: int) -> Any:
    from provisa.api.mcp.table_edit import read_table, table_input

    return table_input(await read_table(table_id))


def _column(table_input: Any, name: str) -> Any:
    return next(c for c in table_input.columns if c.name == name)


def _mask_to_null() -> list:
    from provisa.api.admin.types import MaskEntryInput, MaskSpecInput

    return [MaskEntryInput(mask=MaskSpecInput(type="constant", value=None))]


async def _stored(db: Database, table_id: int, column: str) -> dict:
    from provisa.core.repositories.table import load_columns

    async with db.acquire() as conn:
        return next(c for c in await load_columns(conn, table_id) if c["column_name"] == column)


async def test_a_steward_masks_and_grants_a_column_of_its_domain_without_table_registration(plane):
    edited = await _input(plane.ids["orders"])
    _column(edited, "amount").masks = _mask_to_null()
    _column(edited, "id").visible_to = ["sales_role"]
    _column(edited, "email").fake = "email()"  # sensitive: sensitive_data
    result = await M().update_table(_info(plane.steward), edited)
    assert result.success is True, result.message
    stored_mask = (await _stored(plane.db, plane.ids["orders"], "amount"))["masks"][0]["mask"]
    assert stored_mask["type"] == "constant" and stored_mask["value"] is None
    assert (await _stored(plane.db, plane.ids["orders"], "id"))["visible_to"] == ["sales_role"]


async def test_a_steward_may_not_mask_another_domains_column(plane):
    edited = await _input(plane.ids["invoices"])
    _column(edited, "amount").masks = _mask_to_null()
    result = await M().update_table(_info(plane.steward, "finance_reader"), edited)
    assert result.success is False
    assert "amount (masks)" in result.message and "'finance'" in result.message
    assert (await _stored(plane.db, plane.ids["invoices"], "amount"))["masks"] == []


async def test_a_steward_may_not_change_anything_but_hiding(plane):
    edited = await _input(plane.ids["orders"])
    edited.description = "renamed"
    with pytest.raises(PermissionError, match="table_registration.*description"):
        await M().update_table(_info(plane.steward), edited)


async def test_a_stewards_save_keeps_what_its_form_leaves_unset(plane):
    # A form that omits a setting it does not govern (here the modeling role) leaves it as stored.
    edited = await _input(plane.ids["orders"])
    edited.modeling_role = strawberry.UNSET
    _column(edited, "amount").masks = _mask_to_null()
    result = await M().update_table(_info(plane.steward), edited)
    assert result.success is True, result.message
    from provisa.core.repositories import table as table_repo

    async with plane.db.acquire() as conn:
        assert (await table_repo.get(conn, plane.ids["orders"]))["modeling_role"] == "fact"


async def test_a_steward_may_not_clear_what_it_does_not_govern(plane):
    edited = await _input(plane.ids["orders"])
    edited.modeling_role = None  # sent, so it clears
    with pytest.raises(PermissionError, match="modeling_role"):
        await M().update_table(_info(plane.steward), edited)


async def test_a_steward_may_not_set_what_it_does_not_govern(plane):
    edited = await _input(plane.ids["orders"])
    edited.modeling_role = "dimension"
    with pytest.raises(PermissionError, match="modeling_role"):
        await M().update_table(_info(plane.steward), edited)


async def test_a_table_editor_without_the_governance_rights_may_not_mask_or_grant(plane):
    edited = await _input(plane.ids["orders"])
    _column(edited, "amount").masks = _mask_to_null()
    _column(edited, "id").visible_to = ["sales_role"]
    result = await M().update_table(_info("editor"), edited)
    assert result.success is False
    assert "masking_config" in result.message and "column_grant" in result.message


async def test_a_table_editor_still_sets_a_fake_on_a_column_that_is_not_sensitive(plane):
    edited = await _input(plane.ids["orders"])
    _column(edited, "amount").fake = "uniform(min=1, max=9)"
    result = await M().update_table(_info("editor"), edited)
    assert result.success is True, result.message


# --- roles: user_management reaches the role's existing domains ----------------------------------


async def test_access_config_does_not_admit_role_definitions(plane):
    with pytest.raises(ApiError, match="user_management"):
        await roles_router.update_role(
            "sales_role",
            roles_router.UpdateRoleBody(capabilities=["usage"]),
            _request(plane.steward),
        )


async def test_a_role_reaching_another_domain_is_neither_edited_nor_deleted(plane):
    request = _request("admin_sales")
    with pytest.raises(ApiError, match="'finance'"):
        await roles_router.update_role(
            "finance_role", roles_router.UpdateRoleBody(domain_access=["sales"]), request
        )
    with pytest.raises(ApiError, match="'finance'"):
        await roles_router.delete_role("finance_role", request)
    with pytest.raises(PermissionError, match="'finance'"):
        await M().delete_role(_info("admin_sales"), "finance_role")


# --- command reclassification (access_config) ----------------------------------------------------


async def test_a_steward_declares_its_domains_command_read_safe(plane):
    body = actions_router.KindInput(kind="query")
    result = await actions_router.reclassify_function(_request(plane.steward), "of_sales", body)
    assert result["kind"] == "query"


async def test_reclassifying_another_domains_command_is_refused(plane):
    body = actions_router.KindInput(kind="query")
    with pytest.raises(ApiError, match="'finance'"):
        await actions_router.reclassify_function(_request(plane.steward), "of_finance", body)
    async with plane.db.acquire() as conn:
        kind = (
            await conn.execute_core(
                select(tracked_functions.c.kind).where(tracked_functions.c.name == "of_finance")
            )
        ).scalar_one()
    assert kind == "mutation"
