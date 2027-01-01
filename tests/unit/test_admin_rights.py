# Copyright (c) 2026 Kenneth Stott
# Canary: e64b1a08-2f7d-4c93-85ce-b9d07a3f1c52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which admin actions a set of rights may use, read from the handlers' own checks (REQ-2246):
nothing the handlers would allow is withheld, and what they refuse whatever is asked is."""

# Requirements: REQ-2246

from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import Depends, FastAPI, Request

from provisa.api.admin.capabilities import (
    has_capability_request,
    require_capability_request,
    right_domain_refusal,
)
from provisa.api.mcp import admin_api, admin_rights
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.security.rights import Capability

pytestmark = pytest.mark.unit

_ALL = frozenset(c.value for c in Capability)


def _rights(role: str) -> frozenset[str]:
    return frozenset(STANDARD_ROLE_RIGHTS[role])


@pytest.fixture(scope="module")
def app():
    """The mounted application, the process-wide settings its build binds put back after."""
    from provisa.api import otel_setup
    from provisa.api.app import create_app
    from provisa.core import settings_registry

    saved = pytest.MonkeyPatch()
    for module, name in (
        (settings_registry, "_config"),
        (settings_registry, "_frozen"),
        (otel_setup, "_attached"),
    ):
        saved.setattr(module, name, getattr(module, name))
    try:
        yield create_app()
    finally:
        saved.undo()


def test_no_action_is_withheld_from_a_person_holding_every_right(app):
    for kind in ("query", "mutation"):
        assert admin_rights.fields_of(kind, _ALL) == admin_api.root_fields(kind).keys()
    routes = {(method, route.path) for method, route in admin_api.action_routes(app)}
    assert admin_rights.routes_of(app, _ALL) == routes


# A mutation, and the right (or rights, any one) its resolver asks for: each read off the resolver.
_MUTATIONS = {
    "createSource": {"source_registration"},
    "deleteSource": {"source_registration"},
    "createRole": {"user_management"},
    "updateRelationship": {"create_relationship"},
    "assignTag": {
        "table_registration",
        "sensitive_data",
        "glossary_rw",
        "data_product_rw",
        "masking_config",
        "user_management",
        "org_settings",
        "agent_rw",  # REQ-2465: an agent's owner tags it
    },
    "refreshMv": {"table_registration", "create_view"},  # REQ-2516: its author refreshes it
    "createScheduledTask": {"query_development"},
    "revokeRoleFromObject": {"create_view", "table_registration"},
}


@pytest.mark.parametrize("mutation", sorted(_MUTATIONS))
def test_a_mutation_is_open_to_exactly_the_rights_its_resolver_asks_for(mutation):
    opened = {r for r in _ALL if mutation in admin_rights.fields_of("mutation", frozenset({r}))}
    assert opened == _MUTATIONS[mutation]


def test_an_action_queued_as_a_request_is_open_without_its_right():
    """REQ-434: createRelationship queues a request for a person who lacks the right."""
    assert "createRelationship" in admin_rights.fields_of("mutation", frozenset())


@pytest.mark.parametrize(
    "route, rights",
    [
        (("POST", "/admin/orgs/{org_id}/code-uploads/archive"), {"source_registration"}),
        (("POST", "/admin/glossary/terms"), {"glossary_rw"}),
        (("PUT", "/admin/column-rules"), {"column_grant", "masking_config"}),
        (
            ("POST", "/admin/orgs/{org_id}/environments"),
            {"environment_management", "environment_owned_management"},
        ),
    ],
)
def test_a_route_is_open_to_the_rights_its_handler_asks_for(app, route, rights):
    opened = {r for r in _ALL if route in admin_rights.routes_of(app, frozenset({r}))}
    assert opened == rights


def test_a_deployment_route_needs_both_platform_rights(app):
    route = ("PUT", "/admin/federation-engine")
    both = frozenset({"platform_settings", "cross_org"})
    assert route in admin_rights.routes_of(app, both)
    assert route not in admin_rights.routes_of(app, _rights("org_admin") - both)


def test_a_viewer_a_steward_and_an_admin_may_do_more_in_turn(app):
    for opened in (
        lambda r: admin_rights.fields_of("query", r),
        lambda r: admin_rights.fields_of("mutation", r),
        lambda r: admin_rights.routes_of(app, r),
    ):
        viewer, steward, admin = (
            opened(_rights(r)) for r in ("viewer", "data_steward", "org_admin")
        )
        assert viewer < steward < admin


def _open(handler, rights: set[str], **extra) -> bool:
    app = FastAPI()
    app.get("/admin/probe", **extra)(handler)
    return ("GET", "/admin/probe") in admin_rights.routes_of(app, frozenset(rights))


async def _by_loop(request: Request, name: str = ""):
    for right in ("create_view", "org_settings"):
        if name == right:
            continue
        require_capability_request(request, right)


async def _changed_in_place(request: Request):
    needed = set()
    needed.add("create_view")
    if not needed:
        require_capability_request(request, "org_settings")


async def _caught(request: Request):
    try:
        require_capability_request(request, "create_view")
    except Exception:
        return {"none": True}


async def _by_object(request: Request, kind: str):
    require_capability_request(request, "create_view" if kind == "metric" else "org_settings")


async def _by_domain(request: Request, domain: str):
    if right_domain_refusal(request.state.identity, None, "create_view", {domain}) is not None:
        raise PermissionError(domain)


async def _either(request: Request):
    if not has_capability_request(request, "create_view"):
        require_capability_request(request, "org_settings")


@pytest.mark.parametrize(
    "handler, rights, expected",
    [
        # What cannot be decided is left to the check when it runs.
        (_by_loop, set(), True),
        (_changed_in_place, set(), True),
        (_caught, set(), True),
        (_by_object, {"create_view"}, True),
        (_by_object, set(), False),
        (_by_domain, {"create_view"}, True),
        (_by_domain, set(), False),
        (_either, {"org_settings"}, True),
        (_either, {"glossary_rw"}, False),
    ],
)
def test_only_a_certain_refusal_withholds_an_action(handler, rights, expected):
    assert _open(handler, rights) is expected


async def _gate(request: Request) -> None:
    require_capability_request(request, "org_settings")


async def _nothing():
    return {}


def test_a_check_made_by_a_dependency_counts():
    assert not _open(_nothing, set(), dependencies=[Depends(_gate)])
    assert _open(_nothing, {"org_settings"}, dependencies=[Depends(_gate)])


def test_a_renamed_check_fails_the_build(monkeypatch):
    admin_rights.check_gates()
    monkeypatch.setitem(
        admin_rights._GATES, ("provisa.api.admin.capabilities", "gone"), lambda *_: None
    )
    with pytest.raises(RuntimeError, match="gone"):
        admin_rights.check_gates()


class _StoreReached(Exception):
    """The real resolver read the org's store, which these tests do not have."""


def _no_store(_self):
    raise _StoreReached


# The resolvers that look the object up in the org's store before they check.
_READS_FIRST = {
    "createDataProduct",
    "updateDataProduct",
    "restoreModelObject",
    "citeTagAssignment",
    "unciteTagAssignment",
    "setTableRegion",
    "withdrawTable",
    "putBackTable",
}


@pytest.mark.parametrize("role", ["viewer", "data_steward", "source_admin"])
async def test_the_real_resolver_refuses_every_action_that_is_withheld(monkeypatch, role):
    from provisa.api.app import state

    held = {role: {"id": role, "capabilities": sorted(_rights(role)), "domain_access": ["*"]}}
    for name in ("roles", "platform_roles"):
        monkeypatch.setattr(type(state), name, property(lambda _self: held))
    monkeypatch.setattr(type(state), "model_db", property(_no_store))
    identity = SimpleNamespace(user_id="ada", acting_roles=[role], roles=[role])
    request = SimpleNamespace(
        state=SimpleNamespace(identity=identity, active_org_id="acme", role=role)
    )
    info = SimpleNamespace(context={"request": request})
    allowed = []
    for kind in ("query", "mutation"):
        for name, field in admin_api.root_fields(kind).items():
            if name in admin_rights.fields_of(kind, _rights(role)):
                continue
            resolver = field.extensions["strawberry-definition"].base_resolver.wrapped_func
            args = {p: MagicMock() for p in inspect.signature(resolver).parameters}
            args.update({k: v for k, v in {"self": None, "info": info}.items() if k in args})
            try:
                answer = resolver(**args)
                answer = await answer if inspect.isawaitable(answer) else answer
            except PermissionError:
                continue
            except _StoreReached:
                assert name in _READS_FIRST, name
                continue
            if getattr(answer, "success", None) is not False:
                allowed.append(name)
    assert allowed == []
