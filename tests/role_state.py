# Copyright (c) 2026 Kenneth Stott
# Canary: cde31c01-6cf1-4f52-b91a-eaedbd1e29da
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stand-in state for a unit test, holding its roles' surfaces as the real state does.

The real state keeps ONE object per role (``provisa.api.role_surface.RoleSurface``) and shows
``schemas`` / ``contexts`` / ``rls_contexts`` / ``table_path_maps`` / ``proto_files`` as views of
it; a request takes the object once. ``RoleState`` is ``SimpleNamespace`` with exactly that: a
test still writes ``RoleState(contexts={...}, rls_contexts={...}, roles=...)`` and reads or
changes ``state.contexts["analyst"]``, and code under test that takes the role's surface gets
one built from those parts.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from provisa.api.role_surface import RoleSurface, SurfacePart, set_part
from provisa.gql.pgq.declared import DeclaredGraphs

_PARTS = {
    "schemas": "schema",
    "contexts": "context",
    "rls_contexts": "rls",
    "table_path_maps": "table_path_map",
    "proto_files": "proto",
}


class RoleState(SimpleNamespace):
    def __init__(self, **attrs: Any) -> None:
        surfaces: dict[str, RoleSurface] = attrs.pop("surfaces", None) or {}
        parts = {name: attrs.pop(name) for name in list(attrs) if name in _PARTS}
        if "mv_registry" not in attrs:
            # As the real state: it always holds a registry, empty until a view is registered.
            from provisa.mv.registry import MVRegistry

            attrs["mv_registry"] = MVRegistry()
        # As the real state of an org that records no member attributes, declares no attribute
        # (its own empty list) and has named no derived role (REQ-1382, REQ-2057).
        attrs.setdefault("user_attributes", {})
        attrs.setdefault("settings_overrides", {"derived_roles": []})
        attrs.setdefault("meta_qualifiers", {})
        # As the real state of a deployment with no control plane bound (AppState.admin_db).
        attrs.setdefault("admin_db", None)
        # As the real state of a deployment with no sign-in bound (AppState.auth_middleware_active).
        attrs.setdefault("auth_middleware_active", False)
        # As the real state of a generation no request has acted as a set of roles in yet.
        attrs.setdefault("meta_roles", {})
        # As the real state: the runtime always holds the entitlements it loaded (REQ-2219),
        # none until an org grants any.
        attrs.setdefault("held_entitlements", {})
        # As the real state: the runtime always holds the commands it loaded, none here.
        attrs.setdefault("tracked_functions", {})
        # As the real state of an org serving no entity link table (REQ-2281).
        attrs.setdefault("entity_link_inputs", [])
        attrs.setdefault("entity_value_inputs", {})
        attrs.setdefault("entity_held_inputs", [])
        attrs.setdefault("entity_held_whole", frozenset())
        # As the real state: the model always holds its declared graphs, none until one is made.
        attrs.setdefault("property_graphs", DeclaredGraphs())
        # As the real state: the runtime always holds the masks it loaded, none until a column has one.
        attrs.setdefault("masking_rules", {})
        # As the real state of an org with no tag- or classification-keyed column rule (REQ-2278).
        attrs.setdefault("ruled_columns", {})
        # As the real state of an org with no column transform registered (REQ-2131).
        attrs.setdefault("column_transforms", {})
        # As the real state bound to no org: no control plane (AppState.model_db).
        attrs.setdefault("model_db", None)
        # As the real state before startup: no gRPC server started and no HTTP surface mounted.
        attrs.setdefault("_grpc_server", None)
        attrs.setdefault("http_surfaces", frozenset())
        # As the real state: each role it serves a surface for is a stored role (here, with no
        # limits of its own).
        attrs.setdefault(
            "roles", {r: {"id": r, "description": ""} for r in parts.get("contexts") or {}}
        )
        # As the real state of a deployment granting no platform right (AppState.platform_roles).
        attrs.setdefault("platform_roles", {})
        # As the real state of a single deployment (AppState.multitenancy); a test about a tenant
        # org says True.
        attrs.setdefault("multitenancy", False)
        # As the real state: a generation, its plan store and the sources' types (no source here).
        attrs.setdefault("schema_boot_id", "boot")
        attrs.setdefault("schema_version", 1)
        # As the real state's model (GovernedModel.saved_at): none of its parts saved since a build.
        attrs.setdefault("saved_at", {})
        attrs.setdefault("source_types", {})
        if "compiled_query_cache" not in attrs:
            from provisa.compiler.compiled_query_cache import CompiledQueryCache

            attrs["compiled_query_cache"] = CompiledQueryCache(ttl_seconds=0.0, expires=False)
        # As the real state: the org's runtime, whose sources all have their connection (REQ-1942).
        attrs.setdefault(
            "_active_runtime", lambda: SimpleNamespace(unbound_sources=frozenset(), env="prod")
        )
        if "org_registry" not in attrs:
            # As the real state: it always holds a registry, empty until an org's runtime is built.
            from provisa.api.org_runtime import OrgRegistry

            attrs["org_registry"] = OrgRegistry()
        super().__init__(surfaces=surfaces, **attrs)
        for name, values in parts.items():
            set_part(self, _PARTS[name], values)

    def __getattr__(self, name: str) -> Any:
        if name in _PARTS:
            return SurfacePart(self, _PARTS[name])
        if name == "view_context":
            # Not given: the model-wide context the real build makes beside the roles' ones,
            # which compiles every table any role's context names.
            return model_context_of(self)
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _PARTS:
            set_part(self, _PARTS[name], value)
        else:
            super().__setattr__(name, value)


def model_context_of(state: Any) -> Any:
    """The model-wide context the real build makes (state.view_context) for a stand-in given only
    its roles' contexts: every table any of them compiles."""
    tables: dict = {}
    table_map: dict = {}
    for held in getattr(state, "surfaces", {}).values():
        ctx = getattr(held, "context", None)
        if ctx is None:
            continue
        tables.update(getattr(ctx, "tables", {}) or {})
        table_map.update(getattr(ctx, "table_map", {}) or {})
    return SimpleNamespace(tables=tables, table_map=table_map)


def _surfaces_from(state: Any) -> dict[str, RoleSurface]:
    holder = SimpleNamespace(surfaces={})
    for name, part in _PARTS.items():
        values = getattr(state, name, None)
        if isinstance(values, dict):
            set_part(holder, part, values)
    return holder.surfaces


def with_surfaces(state: Any) -> Any:
    """For a stand-in built another way (a ``MagicMock``, a class with attributes): give it the
    ``surfaces`` its part maps describe. Returns ``state``.

    A mock gets them live — read from its part maps each time ``surfaces`` is asked for — so
    the usual ``state = MagicMock(); state.contexts = {...}`` works wherever this is called,
    and so does a part a test replaces later. Anything else gets them as they stand now.
    """
    from unittest.mock import Mock

    if isinstance(state, Mock):
        # Every mock instance has a class of its own, so this reaches no other mock.
        type(state).surfaces = property(_surfaces_from)
        if "view_context" not in vars(state):
            type(state).view_context = property(model_context_of)
    else:
        state.surfaces = _surfaces_from(state)
    return state
