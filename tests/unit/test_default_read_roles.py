# Copyright (c) 2026 Kenneth Stott
# Canary: e309d5da-e75d-4c27-b2c9-dec49e9c427a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2365: a new column's grant list starts as the org's default read roles plus the registering
role. The default read roles are an org setting, Viewer unless the org stored another list, each an
existing role of the org; the setting is read at registration and never rewrites a stored column."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api.admin._hiding_guard import grant_edit_refusal
from provisa.api.admin.settings_router import _columns_block
from provisa.api.errors import ApiError
from provisa.core import request_context
from provisa.core.models import Column, Table
from provisa.security.default_grant import (
    default_read_grant,
    default_read_roles,
    with_read_grant,
)

ORG = "acme"


@pytest.fixture
def org_rows():
    """The acting org's settings rows, as its runtime holds them; empty until a test stores some."""
    rows: dict = {}
    request_context.register_org_overrides_provider(lambda: rows)
    token = request_context.current_org.set(ORG)
    yield rows
    request_context.current_org.reset(token)
    request_context.register_org_overrides_provider(None)


def _table(*columns: Column) -> Table:
    return Table(
        source_id="src",
        domain_id="sales",
        schema="public",
        table="orders",
        columns=list(columns),
    )


def test_the_default_is_viewer(org_rows):
    assert default_read_roles() == ["viewer"]
    assert default_read_grant("steward") == ["steward", "viewer"]


def test_a_changed_setting_replaces_viewer(org_rows):
    org_rows["columns"] = {"default_read_roles": ["analyst", "auditor"]}
    assert default_read_roles() == ["analyst", "auditor"]
    assert default_read_grant("steward") == ["analyst", "auditor", "steward"]


def test_an_empty_setting_leaves_only_the_registering_role(org_rows):
    org_rows["columns"] = {"default_read_roles": []}
    assert default_read_grant("steward") == ["steward"]


def test_a_set_of_roles_acting_together_registers_its_members(org_rows):
    org_rows["columns"] = {"default_read_roles": ["analyst"]}
    assert default_read_grant("meta:a+b") == ["a", "analyst", "b"]


def test_registration_fills_a_new_column_from_the_setting(org_rows):
    org_rows["columns"] = {"default_read_roles": ["analyst"]}
    model = with_read_grant(
        _table(
            Column(name="id", visible_to=[]),
            Column(name="email", visible_to=["steward"]),
        ),
        "developer",
    )
    grants = {c.name: c.visible_to for c in model.columns}
    assert grants == {"id": ["analyst", "developer"], "email": ["steward"]}


def test_changing_the_setting_never_rewrites_a_stored_column(org_rows):
    registered = with_read_grant(_table(Column(name="id", visible_to=[])), "developer")
    assert registered.columns[0].visible_to == ["developer", "viewer"]
    updated: list = []
    stored = _columns_block(
        SimpleNamespace(roles={"analyst": {}}),
        {"default_read_roles": ["analyst"]},
        {},
        updated,
    )
    org_rows["columns"] = stored
    # The save stores the org's row and nothing else; the column registered before keeps its list.
    assert stored == {"default_read_roles": ["analyst"]}
    assert updated == ["columns.default_read_roles"]
    assert registered.columns[0].visible_to == ["developer", "viewer"]
    again = with_read_grant(registered, "developer")
    assert again.columns[0].visible_to == ["developer", "viewer"]


def test_the_setting_must_name_roles_of_the_org():
    state = SimpleNamespace(roles={"viewer": {}, "analyst": {}})
    with pytest.raises(ApiError) as refused:
        _columns_block(state, {"default_read_roles": ["analyst", "ghost"]}, {}, [])
    assert refused.value.code == "settings.default_read_roles_unknown"
    assert "ghost" in str(refused.value.detail)


@pytest.mark.parametrize("given", ["viewer", [1], [""], {"a": 1}])
def test_the_setting_must_be_a_list_of_role_ids(given):
    state = SimpleNamespace(roles={"viewer": {}})
    with pytest.raises(ApiError) as refused:
        _columns_block(state, {"default_read_roles": given}, {}, [])
    assert refused.value.code == "settings.default_read_roles_invalid"


def test_an_unknown_field_is_refused():
    with pytest.raises(ApiError) as refused:
        _columns_block(SimpleNamespace(roles={}), {"other": 1}, {}, [])
    assert refused.value.code == "settings.columns_unknown_key"


def test_null_clears_the_setting_back_to_viewer(org_rows):
    cleared = _columns_block(
        SimpleNamespace(roles={}),
        {"default_read_roles": None},
        {"columns": {"default_read_roles": ["analyst"]}},
        [],
    )
    assert cleared is None
    assert default_read_roles() == ["viewer"]


def test_a_default_read_role_may_be_removed_by_the_role_it_names(org_rows):
    """Removing a default read role is how a column is made sensitive, so it is not the acting
    role's own read even when the acting role is that role."""
    org_rows["columns"] = {"default_read_roles": ["analyst"]}
    stored = {"email": {"column_name": "email", "visible_to": ["analyst", "steward"]}}
    model = SimpleNamespace(columns=[SimpleNamespace(name="email", visible_to=["steward"])])
    assert grant_edit_refusal(stored, model, "analyst") is None
