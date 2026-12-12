# Copyright (c) 2026 Kenneth Stott
# Canary: e7e8dec4-2da5-490b-a122-4374882219a1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Derived roles: roles a user holds because of what their attributes say (REQ-2057).

The org declares which attributes become roles (``derived_roles``). For each declared type ``t``
whose value ``v`` the user's attributes give (the org's record over the identity provider's
claims, :mod:`provisa.auth.attributes`), the user holds the parent role ``t`` and its sub-role
``t__v``. No value: neither. A derived role carries no rights and is never granted by hand: a grant
list names it like any role, and a request acts as it only by naming it, as with any role.
"""

# Requirements: REQ-2057, REQ-1382

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from provisa._encoders.token import role_names
from provisa.auth.attributes import effective, idp_attributes, normalize_name
from provisa.core.models import DerivedRole

#: Between an attribute and its value in a sub-role's id, as in a GraphQL path.
SEPARATOR = "__"


def sub_role_id(attribute: str, value: str) -> str:
    return f"{attribute}{SEPARATOR}{value}"


def held_derived_roles(declared: Iterable[str], attributes: Mapping[str, str]) -> dict[str, str]:
    """derived role id -> its parent ('' for a parent), for every declared attribute the user's
    resolved ``attributes`` give a value."""
    held: dict[str, str] = {}
    for attribute in declared:
        name = normalize_name(attribute)
        value = attributes.get(name)
        if value is None or value == "":
            continue
        held[name] = ""
        held[sub_role_id(name, value)] = name
    return held


def named_unsecured(
    names: Iterable[str], declared: Iterable[str]
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """An unsecured request's named roles split (REQ-2057, REQ-2035): the data roles, the declared
    derived roles it names -- held, each with its parent, as unsecured mode takes any role it is
    named at its word -- and the attributes those imply (``region__eu``: region=eu), which bind its
    session variables. A signed-in request holds a derived role only by its claims, never so."""
    types = {normalize_name(t) for t in declared}
    roles: list[str] = []
    held: dict[str, str] = {}
    attributes: dict[str, str] = {}
    for name in names:
        attribute, sep, value = name.partition(SEPARATOR)
        if sep and value and attribute in types:
            held[name] = attribute
            held.setdefault(attribute, "")
            attributes[attribute] = value
        elif name in types:
            held.setdefault(name, "")
        else:
            roles.append(name)
    return roles, held, attributes


def unsecured_acting_role(state, roles: list[str], held: Mapping[str, str]) -> str:
    """The role an unsecured request acts as from its :func:`named_unsecured` split (REQ-1952):
    one data role naming no derived role is that role; a set, or any named derived role, acts as
    its meta-role, built in the org bound now. Named with no data role it reaches no data
    (PermissionError)."""
    from provisa.security.meta_role import ensure_meta_role

    if held:
        return ensure_meta_role(state, roles, tuple(held))
    if len(set(roles)) > 1:
        return ensure_meta_role(state, roles)
    return roles[0]


def unsecured_principal(state, requested: str) -> tuple[str, dict[str, str]]:
    """The role an unsecured call naming ``requested`` (one role, or a comma-separated set) acts
    as, and the session variables it binds -- what the HTTP middleware resolves and binds for
    ``X-Provisa-Role``, for a transport that reads its own role (gRPC, Flight; REQ-1952). A named
    derived role binds its attribute (``region__eu``: region=eu), which a row filter reads. A
    meta-role named directly is refused (MetaRoleNamed)."""
    from provisa.security.meta_role import refuse_named_meta_role

    names = role_names(requested)
    refuse_named_meta_role(names)
    roles, held, attributes = named_unsecured(names, declared_derived_roles(state))
    role = unsecured_acting_role(state, roles, held)
    return role, principal_session_vars(None, attributes, role)


def declared_derived_role_entries(state) -> list[DerivedRole]:  # REQ-2078
    """The derived roles the bound org declares, each an attribute and its description: its own
    ``derived_roles`` setting (org_settings) where it has one, which replaces the deployment
    config's as every org-owned key does (REQ-1349, ``org_settings.merge_org_overrides``)."""
    overrides = state.settings_overrides
    if "derived_roles" in overrides:
        return [DerivedRole.model_validate(e) for e in overrides["derived_roles"]]
    if state.config is None:
        # A first start with no config file yet (app._load_and_build returns before loading one;
        # the server runs unsecured for its setup): no config declares any (REQ-2057).
        return []
    return list(state.config.derived_roles)


def declared_derived_roles(state) -> list[str]:
    """The attributes the bound org declares as derived roles."""
    return [e.attribute for e in declared_derived_role_entries(state)]


def principal_bindings(
    raw_claims: Mapping | None, org_attributes: Mapping[str, str], declared: Iterable[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """What one authenticated principal binds, on every transport: its resolved attributes (the
    session variables a row filter reads, before ``user_id`` and ``role``) and the derived roles
    they make it hold."""
    attributes = effective(idp_attributes(raw_claims), org_attributes)
    return attributes, held_derived_roles(declared, attributes)


def principal_of(state: Any, identity: Any) -> tuple[dict[str, str], dict[str, str]]:
    """:func:`principal_bindings` for ``identity`` in the org bound now: the attributes the org
    records for it (its runtime build, REQ-1382) over its provider's claims, and the attributes
    the org declares. For a transport that authenticates its own caller (Flight, gRPC, Bolt,
    pgwire, MCP); HTTP binds the same from its middleware."""
    org = state.user_attributes.get(identity.user_id, {})
    return principal_bindings(identity.raw_claims, org, declared_derived_roles(state))


def principal_session_vars(
    user_id: str | None, attributes: Mapping[str, str], role_id: str | None
) -> dict[str, str]:
    """The session variables a principal binds (REQ-1682): its resolved attributes, then
    ``user_id``, ``role`` and ``acting_roles`` from the acting identity."""
    from provisa.core.request_context import ACTING_ROLES_VAR, OWNED_PRODUCTS_VAR
    from provisa.security.meta_role import members_of

    out = dict(attributes)
    if user_id and user_id != "anonymous":
        out["user_id"] = str(user_id)
    # REQ-2188: bound here and nowhere else, over any attribute of the name: a client never says
    # which roles a rule reads it acting as.
    out.pop(ACTING_ROLES_VAR, None)
    # REQ-2219: the products a person owns are read from their rows by the model store alone.
    out.pop(OWNED_PRODUCTS_VAR, None)
    if role_id:
        out["role"] = str(role_id)
        out[ACTING_ROLES_VAR] = ",".join(members_of(str(role_id)))
    return out


@contextmanager
def principal_scope(state: Any, identity: Any, role_id: str | None) -> Iterator[None]:
    """Bind ``identity``'s session variables, acting as ``role_id``, for one call of a transport
    that authenticates its own caller, as the HTTP middleware binds them for a request."""
    from provisa.entitlements.runtime import entitlements_scope  # REQ-2219

    attributes, _held = principal_of(state, identity)
    with (
        session_vars_scope(principal_session_vars(identity.user_id, attributes, role_id)),
        entitlements_scope(identity),
    ):
        yield


@contextmanager
def session_vars_scope(values: dict[str, str]) -> Iterator[None]:
    """Bind ``values`` as the session variables for one call (REQ-1682)."""
    from provisa.core.request_context import reset_session_vars, set_session_vars

    token = set_session_vars(values)
    try:
        yield
    finally:
        reset_session_vars(token)


def bind_principal_session_vars(state: Any, identity: Any, role_id: str | None) -> None:
    """Bind ``identity``'s session variables, acting as ``role_id``, for the call being served in
    this context -- for a transport that binds each call's principal in a context of the call's
    own (gRPC's RPC context, an Airport handler thread), where every call binds its own before
    it runs a statement."""
    from provisa.core.request_context import set_session_vars
    from provisa.entitlements.runtime import bind_entitlements  # REQ-2219

    attributes, _held = principal_of(state, identity)
    set_session_vars(principal_session_vars(identity.user_id, attributes, role_id))
    bind_entitlements(identity)


#: The attribute a regional node's own region is carried as, on its service calls.
REGION_CLAIM = "region"


def service_acting_role(state: Any, role_id: str) -> str:
    """The role a service call this node makes on its own behalf acts as (REQ-2057): ``role_id``
    with the node's region derived role -- ``region`` and ``region__<node region>`` -- in its set,
    so a grant to the region reaches the node's own work (a trigger run). A node with no region
    acts as ``role_id`` alone. Never for a user's request: a user's region never comes from the
    node."""
    from provisa.core import process_region
    from provisa.core.regions import DEFAULT_REGION
    from provisa.security.meta_role import ensure_meta_role

    node_region = process_region.region()
    if node_region == DEFAULT_REGION:
        return role_id
    return ensure_meta_role(
        state, [role_id], (REGION_CLAIM, sub_role_id(REGION_CLAIM, node_region))
    )
