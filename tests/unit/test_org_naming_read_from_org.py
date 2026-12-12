# Copyright (c) 2026 Kenneth Stott
# Canary: e826d972-6d66-4da6-bd77-3669eaa48f83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An org's conventions and domain prefix are its own settings only (REQ-1327).

On a node whose configuration file states other naming, a command is registered under the GraphQL
field the org's own schema gives it, and GET /admin/settings shows the org what it runs under: the
values it set, and the defaults for the rest. The export's naming block is covered by
test_apply_writes_org_naming, the domain mode by test_org_domain_policy_from_org."""

# Requirements: REQ-1327, REQ-1156, REQ-471

from __future__ import annotations

import types
from typing import Any, cast

import pytest
from sqlalchemy import insert

from provisa.api.app import AppState
from provisa.api.org_runtime import OrgRuntime
from provisa.compiler import naming
from provisa.core.request_context import (
    register_org_overrides_provider,
    reset_current_org,
    set_current_org,
)
from provisa.core.schema_org import creation_requests, tracked_functions, tracked_webhooks

ORG = "acme"
#: The naming of the node's file, which no org may read.
FILE = {"domain_prefix": True, "convention": "snake", "sql_convention": "apollo_graphql"}
DOMAINS = [{"id": "orders", "description": "Orders"}, {"id": "outlets", "description": "Outlets"}]


@pytest.fixture
def runtime(control_plane, monkeypatch):
    """A worker serving ``acme`` on a node whose file states FILE."""
    rt = OrgRuntime(org_id=ORG)
    rt.model_db = rt.tenant_db = control_plane.org()
    state = AppState()
    state.org_registry.set(ORG, rt)
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.api.admin.settings_router.read_config", lambda: {"naming": FILE})
    monkeypatch.setattr("provisa.core.request_context._org_overrides_provider", None)
    register_org_overrides_provider(lambda: rt.settings_overrides)
    naming.configure(gql="apollo_graphql", sql="snake")
    token = set_current_org(ORG)
    yield rt
    reset_current_org(token)


@pytest.mark.parametrize(
    ("own", "prefix", "field"),
    [
        (None, "", "Pet"),
        ({"convention": "snake"}, "", "_pet"),
        ({"domain_prefix": True}, "orders__", "Pet"),
        ({"domain_prefix": True, "convention": "snake"}, "orders__", "_pet"),
        ({"domain_prefix": True, "use_domains": False}, "", "Pet"),
    ],
)
async def test_a_commands_field_is_named_by_the_orgs_own_naming(runtime, own, prefix, field):
    from provisa.api.app import state
    from provisa.api.app_loaders import _load_tracked_functions_and_webhooks

    if own is not None:
        runtime.settings_overrides = {"naming": own}
    async with runtime.model_db.acquire() as conn:
        await conn.execute_core(
            insert(tracked_functions).values(
                name="add_pet", domain_id="orders", impl_kind="python", function_name="add_pet"
            )
        )
        await conn.execute_core(
            insert(tracked_webhooks).values(name="drop_pet", domain_id="orders")
        )
        await conn.execute_core(
            insert(creation_requests).values(
                request_type="webhook",
                capability="create_webhook",
                payload={"name": "drop_pet"},
                status="executed",
            )
        )
        await _load_tracked_functions_and_webhooks(conn, [], DOMAINS)

    ours = {k for k, f in state.tracked_functions.items() if f["name"] == "add_pet"}
    assert ours == {"add_pet", f"{prefix}add{field}"}
    assert set(state.tracked_webhooks) == {"drop_pet", f"{prefix}drop{field}"}


@pytest.mark.parametrize(
    "own",
    [
        None,
        {"use_domains": True},
        {"convention": "hasura_graphql"},
        {"domain_prefix": True, "sql_convention": "hasura_graphql"},
    ],
)
async def test_the_settings_show_the_orgs_own_naming(runtime, monkeypatch, own):
    from provisa.api.admin import capabilities
    from provisa.api.admin.settings_router import get_settings

    monkeypatch.setattr(
        capabilities, "_resolved_capabilities", lambda identity, state: {"org_settings"}
    )
    if own is not None:
        runtime.settings_overrides = {"naming": own}
    identity = types.SimpleNamespace(user_id="ada", roles=[])
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id=ORG)
    )
    shown = (await get_settings(cast(Any, request)))["naming"]

    defaults = {"domain_prefix": False, "convention": "apollo_graphql", "sql_convention": "snake"}
    stated = {k: v for k, v in (own or {}).items() if k in defaults}
    assert {k: shown[k] for k in defaults} == {**defaults, **stated}
