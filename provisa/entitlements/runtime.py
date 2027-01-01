# Copyright (c) 2026 Kenneth Stott
# Canary: b1f92ec3-2c80-42f3-b547-8a49ee6aa3a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request's mask: what every surface calls (REQ-2219).

A transport that authenticates a person binds them once per call
(:func:`bind_entitlements`, or :func:`entitlements_scope`), beside its session variables. Then:

* :func:`request_mask` is the person's mask over a role's schema, or None for work no person is
  doing (a model build, a scheduled job), which is not masked;
* :func:`current_mask_hash` is what a cache key includes, empty when nothing is narrowed;
* :func:`govern_for_request` narrows a role's governance context to the request's mask;
* :func:`reaches_agent` is whether the person may use an agent (REQ-2465);
* :func:`warnings` is what a sign-in or the names report shows of a person's lists.
"""

# Requirements: REQ-2219, REQ-2465

from __future__ import annotations

import logging
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from provisa.agents.offer import granted
from provisa.entitlements.index import (
    WILDCARD,
    Finding,
    ObjectIndex,
    OwnedObjects,
    agent_index,
    build_index,
    check_lists,
    covers,
    matches,
    owned_objects,
)
from provisa.entitlements.lists import (
    IDP,
    PROVISA,
    ExpiryRule,
    HeldEntitlements,
    IdpLists,
    effective_lists,
    held_version,
    idp_lists_hash,
    parse_idp_entitlements,
    rule_ends,
)
from provisa.entitlements.mask import EntitlementMask, MemberInput, compute_mask
from provisa.security.inheritance import OWN_DOMAIN_ACCESS
from provisa.security.rights import role_ids_from_claims

log = logging.getLogger(__name__)

_NOTHING_HELD = HeldEntitlements()


def _with_role_rows(
    state: Any, held: HeldEntitlements, role_ids: Collection[str]
) -> HeldEntitlements:
    """``held`` with the rows an Owner or Steward field wrote on any of ``role_ids`` (REQ-2219,
    amended 2026-11-23: a role named makes every person acting as it a holder)."""
    rows = tuple(r for role_id in role_ids for r in state.role_owner_rows.get(role_id, ()))
    if not rows:
        return held
    return HeldEntitlements((*held.lists, *rows), held.expiries)


@dataclass(frozen=True)
class EntitlementRequest:
    """One person's identity-provider lists, as bound for a call. What Provisa holds is read
    where the mask is, in the org the request is bound to.

    ``credential`` is the authenticated identity the surface bound the call for, as it signed in
    (its credential kind and a personal access token's scopes, REQ-1263): what a data-change
    command's admin route is handed as the caller (provisa.api.data_change_commands). None where
    the person was bound again from what a call captured, carrying no credential. Not part of
    what the mask is keyed by."""

    user_id: str
    idp: IdpLists
    idp_hash: str
    acting_roles: tuple[str, ...] = ()
    credential: Any = field(default=None, compare=False, repr=False)


_current: ContextVar[EntitlementRequest | None] = ContextVar("provisa_entitlements", default=None)


def bind_entitlements(identity: Any) -> Token:
    """Bind ``identity``'s lists for the call being served in this context. A token whose lists
    cannot be read raises :class:`~provisa.entitlements.lists.EntitlementClaimError`."""
    idp = parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)
    acting = tuple(role_ids_from_claims(getattr(identity, "acting_roles", None) or ()))
    return _current.set(
        EntitlementRequest(identity.user_id, idp, idp_lists_hash(idp), acting, identity)
    )


def reset_entitlements(token: Token) -> None:
    _current.reset(token)


@contextmanager
def entitlements_scope(identity: Any) -> Iterator[None]:
    """:func:`bind_entitlements` for the block."""
    token = bind_entitlements(identity)
    try:
        yield
    finally:
        reset_entitlements(token)


def captured_entitlements() -> dict | None:
    """The bound person's lists as JSON, to bind again where the call's context is not (a minted
    pgwire session, REQ-2226): without them that session would see the whole role."""
    request = _current.get()
    if request is None:
        return None
    return {"user_id": request.user_id, "idp": request.idp, "idp_hash": request.idp_hash}


@contextmanager
def restored_entitlements(captured: dict | None) -> Iterator[None]:
    """Bind what :func:`captured_entitlements` captured, for the block."""
    if captured is None:
        yield
        return
    idp = {
        kind: {name: tuple(values) for name, values in lists.items()}
        for kind, lists in captured["idp"].items()
    }
    with bound_request_scope(EntitlementRequest(captured["user_id"], idp, captured["idp_hash"])):
        yield


def bound_request() -> EntitlementRequest | None:
    """The person bound to this call, to bind again where later work on their behalf runs outside
    it (a live poll, REQ-286): without it that work would see the whole role. None for no person."""
    return _current.get()


@contextmanager
def bound_request_scope(request: EntitlementRequest | None) -> Iterator[None]:
    """Bind ``request`` (from :func:`bound_request`) for the block: None binds no person, so the
    block is work no person is doing, never a person from the surrounding context."""
    token = _current.set(request)
    try:
        yield
    finally:
        _current.reset(token)


def _role_context(state: Any, role_id: str) -> Any:
    """The compilation context of ``role_id``'s schema, or None for a role with no schema (a
    qualifier a meta-role carries, such as a region's derived role)."""
    from provisa.api.role_surface import role_surface  # noqa: PLC0415

    surface = role_surface(state, role_id)
    return None if surface is None else surface.context


def role_defaults(role: Mapping[str, Any]) -> Mapping[str, list[str]]:
    """The role's default lists. Defaults naming exactly the domains the role is offered to (its
    ceiling: its own stored domain access, before the domain tree and its inherited domains are
    folded in) are the role itself, so a plain role grant is unchanged; they narrow nothing."""
    defaults = dict(role.get("default_entitlements") or {})
    domains = defaults.get("domains")
    if domains is not None and set(domains) == set(role[OWN_DOMAIN_ACCESS]):
        defaults.pop("domains")
    return defaults


def owned_of(state: Any) -> OwnedObjects:
    """The glossary terms and judgment bases the org holds, as lists naming them are checked
    (REQ-2219, OWNER KINDS)."""
    return owned_objects(state.glossary_term_refs, state.judgment_basis_ids)


def _members(role_id: str) -> tuple[str, ...]:
    from provisa.security.meta_role import members_of  # noqa: PLC0415

    return members_of(role_id)


def every_agent(state: Any) -> tuple[tuple[str, str], ...]:
    """(name, domain id) of every agent of the model (REQ-2465)."""
    return tuple((name, domain_id) for name, domain_id, _roles in state.agent_refs)


def _granted_agents(state: Any, role_id: str) -> tuple[tuple[str, str], ...]:
    """(name, domain id) of each agent granted to ``role_id`` or a role it inherits from: the
    ceiling of what a list can select of them (REQ-2465)."""
    from provisa.security.meta_role import reader_chain  # noqa: PLC0415

    return tuple(
        (name, domain_id)
        for name, domain_id, roles in state.agent_refs
        if granted({"roles": roles}, reader_chain(state, role_id))
    )


def _index(state: Any, version: tuple, role_id: str, context: Any) -> ObjectIndex:
    """The objects of ``role_id``'s schema, whose compilation context is ``context``, in bit
    order; built once per model version."""
    names = state.names_table
    products = tuple(state.data_product_refs)
    return state.entitlement_masks.index(
        (version, role_id),
        lambda: build_index(names, context, products, _granted_agents(state, role_id)),
    )


def role_index(state: Any, role_id: str) -> ObjectIndex | None:
    """The objects of ``role_id``'s schema in bit order: what its masks' bits are positions in.
    None for a role with no schema. Raises when there is no model yet."""
    context = _role_context(state, role_id)
    if context is None:
        return None
    if state.names_table is None:
        raise RuntimeError("there is no model yet to index a role's schema against")
    return _index(state, (state.schema_boot_id, state.schema_version), role_id, context)


def _compute(
    state: Any,
    role_id: str,
    request: EntitlementRequest,
    held: HeldEntitlements,
    version: tuple,
    now: datetime,
) -> EntitlementMask:
    cache = state.entitlement_masks
    names = state.names_table
    products = tuple(state.data_product_refs)

    def index_of(role: str, context: Any) -> ObjectIndex:
        return _index(state, version, role, context)

    context = _role_context(state, role_id)
    if context is None:
        raise RuntimeError(f"role {role_id!r} has no schema to compute entitlements against")
    model_index = cache.index(
        (version, "*"), lambda: build_index(names, None, products, every_agent(state))
    )
    members: list[MemberInput] = []
    findings: list[Finding] = []
    owned = owned_of(state)
    for member in _members(role_id):
        member_context = _role_context(state, member)
        role = state.roles.get(member)
        if member_context is None or role is None:
            continue  # a qualifier with no schema of its own reaches nothing
        lists = effective_lists(member, request.idp, held, role_defaults(role))
        findings.extend(check_lists(member, role, lists, model_index, owned))
        expiries = tuple(r for r in held.expiries if r.role_id == member)
        members.append(MemberInput(member, lists, index_of(member, member_context), expiries))
    return compute_mask(role_id, index_of(role_id, context), members, version, now, tuple(findings))


def principal_mask(
    state: Any, principal: str, role_id: str, held: HeldEntitlements, now: datetime
) -> EntitlementMask | None:
    """``principal``'s mask over ``role_id``'s schema at ``now``, from the identity provider's
    lists as the store mirrors them and ``held``: what the admin API reads for a person who need
    not be the caller. None for a role with no schema. Not cached: ``held`` may be a preview."""
    if _role_context(state, role_id) is None:
        return None
    if state.names_table is None:
        raise RuntimeError("there is no model yet to expand entitlement lists against")
    idp = state.idp_entitlements.get(principal, {})
    request = EntitlementRequest(principal, idp, idp_lists_hash(idp))
    version = (state.schema_boot_id, state.schema_version)
    return _compute(state, role_id, request, held, version, now)


def names_anyone(state: Any, role_id: str) -> bool:
    """Whether any list narrows some person acting as ``role_id`` in the org, or ends what one
    holds: without one, every such person is answered as the role is (REQ-2404)."""
    return (
        any(held.lists or held.expiries for held in state.held_entitlements.values())
        or any(state.idp_entitlements.values())
        or any(state.role_owner_rows.values())
        or any(role_defaults(state.roles.get(member, {})) for member in _members(role_id))
    )


@dataclass(frozen=True)
class RoleLists:
    """What narrows one person acting as one role: per kind, where the list in force comes from and
    what it names, and the dated entries that have ended. No model is read for it."""

    lists: Mapping[str, tuple[str, frozenset[str]]]
    ended: tuple[ExpiryRule, ...]


def held_of(state: Any, user_id: str) -> HeldEntitlements:
    """What Provisa holds for the person ``user_id``."""
    return state.held_entitlements.get(user_id, _NOTHING_HELD)


def role_lists(
    role: Mapping[str, Any], role_id: str, idp: IdpLists, held: HeldEntitlements, now: datetime
) -> RoleLists:
    """What narrows, at ``now``, a person holding ``idp`` and ``held`` who acts as ``role``."""
    listed = effective_lists(role_id, idp, held, role_defaults(role))
    return RoleLists(
        {kind: (of.origin, frozenset(of.identifiers)) for kind, of in listed.items()},
        tuple(r for r in held.expiries if r.role_id == role_id and r.ends_at <= now),
    )


def request_mask(state: Any, role_id: str) -> EntitlementMask | None:
    """The bound person's mask over ``role_id``'s schema; None when no person is bound, or when
    there is no model yet and they carry no lists. Lists with no names table to expand them
    against raise: they must not widen to the whole role."""
    request = _current.get()
    if request is None:
        return None
    held = state.held_entitlements.get(request.user_id, _NOTHING_HELD)
    if state.names_table is None:
        if request.idp or held.lists:
            raise RuntimeError(
                "entitlement lists are bound but this model has no names table to expand them"
            )
        return None
    if (
        not request.idp
        and not held.lists
        and not held.expiries
        and not any(role_defaults(state.roles.get(member, {})) for member in _members(role_id))
    ):
        return None  # a plain role grant: nothing narrows it and nothing needs computing
    version = (state.schema_boot_id, state.schema_version)
    key = (role_id, request.idp_hash, held_version(held), version)
    now = datetime.now(UTC)

    def build() -> EntitlementMask:
        mask = _compute(state, role_id, request, held, version, now)
        for finding in mask.findings:
            log.warning("entitlements: %s (%s)", finding.message, finding.code)
        return mask

    return state.entitlement_masks.get_or_build(key, build, now=now)


@dataclass(frozen=True)
class ListReach:
    """Where a list-scoped capability reaches through one role grant at a moment: its list, less
    what the expiry rules passed by then end of it (REQ-2219, EXPIRY RULES END EVERY CAPABILITY
    THEY NAME). A grant that ended is no longer held, so its reach is never asked."""

    identifiers: tuple[str, ...]
    ended: tuple[str, ...]

    def reaches(self, paths: tuple[tuple[str, ...], ...]) -> bool:
        return any(matches(i, paths) for i in self.identifiers) and not any(
            matches(e, paths) for e in self.ended
        )

    def kept(self) -> tuple[str, ...]:
        """The listed identifiers no ended one covers whole."""
        return tuple(i for i in self.identifiers if not any(covers(e, i) for e in self.ended))


def list_reach(
    identifiers: tuple[str, ...] | None,
    origin: str | None,
    rules: Collection[ExpiryRule],
    capability: str,
    kind: str,
    at: datetime,
) -> ListReach:
    """``capability``'s reach through a role grant whose ``kind`` list is ``identifiers`` (None:
    no list, every one) from ``origin``, with ``rules`` (that grant's) applied as of ``at``. The
    identity provider's own expiry counts for its lists: Provisa's rules never touch them."""
    listed = (WILDCARD,) if identifiers is None else identifiers
    if origin == IDP:
        return ListReach(listed, ())
    ended = [i for rule in rules if rule.ends_at <= at for i in rule_ends(rule, capability, kind)]
    return ListReach(listed, tuple(dict.fromkeys(ended)))


def _reaches(
    state: Any, kind: str, paths: tuple[tuple[str, ...], ...], capabilities: Collection[str]
) -> bool:
    """Whether the bound person's ``kind`` lists reach an object spelled ``paths``, through a role
    they act as that holds one of ``capabilities`` (REQ-2219). A role with no ``kind`` list
    reaches every one. An expiry rule passed on the grant ends what it names of that reach.
    Raises when no person is bound: this answers an authorization question, and no person cannot
    be read as anyone."""
    request = _current.get()
    if request is None:
        raise RuntimeError(f"no person is bound to this call: who may reach {kind} cannot be read")
    held = _with_role_rows(
        state,
        state.held_entitlements.get(request.user_id, _NOTHING_HELD),
        [m for role_id in request.acting_roles for m in _members(role_id)],
    )
    wanted = set(capabilities)
    now = datetime.now(UTC)
    for role_id in request.acting_roles:
        for member in _members(role_id):
            role = state.roles.get(member)
            if role is None:
                continue
            listed = effective_lists(member, request.idp, held, role_defaults(role)).get(kind)
            rules = tuple(r for r in held.expiries if r.role_id == member)
            for capability in wanted & set(role.get("capabilities") or ()):
                # The rows Provisa holds for the capability alone (a domain's steward, REQ-2219
                # OWNER KINDS), else the kind's list, else every one (effective._listed).
                own = [
                    i
                    for row in held.lists
                    if row.role_id == member and row.capability == capability
                    for i in row.identifiers
                ]
                if own:
                    identifiers, origin = tuple(own), PROVISA
                elif listed is not None:
                    identifiers, origin = listed.identifiers, listed.origin
                else:
                    identifiers, origin = None, None
                reach = list_reach(identifiers, origin, rules, capability, kind, now)
                if reach.reaches(paths):
                    return True
    return False


def owned_products(state: Any) -> tuple[str, ...]:
    """The ids of the products the bound person owns (REQ-2219, amended 2026-11-23): those a
    data_product_owner row of theirs names, Provisa-held or their identity provider's, on a role
    they act as that holds the capability. A role holding it with no list owns nothing by it.
    Ownership is a person's: with no person bound there is no one to own anything, so a write no
    person makes is held to no product (``entitlements.owners``)."""
    from provisa.entitlements.owners import DATA_PRODUCT_OWNER, owned_by  # noqa: PLC0415

    request = _current.get()
    if request is None:
        return ()
    members = [m for role_id in request.acting_roles for m in _members(role_id)]
    held = _with_role_rows(
        state, state.held_entitlements.get(request.user_id, _NOTHING_HELD), members
    )

    def holds_owner(role_id: str) -> bool:
        # Held by the role or an ancestor: a role holds what its parents hold (REQ-2155).
        return any(
            DATA_PRODUCT_OWNER in ((state.roles.get(anc) or {}).get("capabilities") or ())
            for anc in state.role_chains.get(role_id, [role_id])
        )

    return owned_by(
        held.lists,
        request.idp,
        held.expiries,
        members,
        holds_owner,
        state.data_product_refs,
        datetime.now(UTC),
    )


def reaches_role(state: Any, target_role: str, capabilities: Collection[str]) -> bool:
    """Whether the bound person's ``roles`` lists reach ``target_role``, through a role they act as
    that holds one of ``capabilities`` (REQ-2219). A list naming a role covers it and every role
    with it as an ancestor; a role with no ``roles`` list reaches every role."""
    chain = state.role_chains.get(target_role, [target_role])
    return _reaches(state, "roles", tuple((role.lower(),) for role in chain), capabilities)


def reaches_domain(state: Any, spellings: Collection[str], capabilities: Collection[str]) -> bool:
    """Whether the bound person's ``domains`` lists reach a domain spelled any of ``spellings``
    (its own id and name and its ancestors', REQ-1363: a list naming a parent covers the domains
    under it), through a role they act as that holds one of ``capabilities`` (REQ-2219, REQ-2266:
    a domain's owner is whoever ``domain_steward`` reaches it for)."""
    return _reaches(state, "domains", tuple((s.lower(),) for s in spellings), capabilities)


def reaches_agent(state: Any, role_id: str, agent: Mapping[str, Any]) -> bool:
    """Whether the bound person, acting as ``role_id``, is entitled to ``agent`` (its stored row):
    the one question every way to an agent asks (REQ-2465).

    The roles the agent is granted to are the ceiling: it is reached through a role they act as
    that is granted it, or inherits from one that is, by that role's own lists, less what a passed
    expiry rule ended. No list means what the role is granted; an empty one means none. It is read
    from the agent's row, so it holds from the save, whatever model is built, and for a role with
    no schema. Raises when no person is bound: an agent is offered to a person, and no person
    cannot be read as anyone."""
    from provisa.security.meta_role import reader_chain  # noqa: PLC0415

    request = _current.get()
    if request is None:
        raise RuntimeError("no person is bound to this call: who may use an agent cannot be read")
    held = held_of(state, request.user_id)
    now = datetime.now(UTC)
    index = agent_index(agent["name"], agent["domain_id"])
    acting = (*_members(role_id), *state.meta_qualifiers.get(role_id, ()))
    for member in dict.fromkeys(acting):
        if not granted(agent, reader_chain(state, member)):
            continue
        # A derived role a request was named with has no definition of its own, so no defaults.
        role = state.roles.get(member)
        lists = effective_lists(
            member, request.idp, held, {} if role is None else role_defaults(role)
        )
        rules = tuple(r for r in held.expiries if r.role_id == member)
        reach = compute_mask(member, index, [MemberInput(member, lists, index, rules)], (), now)
        if reach.bits:
            return True
    return False


def warnings(state: Any, role_id: str) -> tuple[Finding, ...]:
    """The flags on the bound person's lists for ``role_id``, for a sign-in or the names report."""
    mask = request_mask(state, role_id)
    return () if mask is None else mask.findings


def current_mask_hash(state: Any, role_id: str) -> str:
    """The hash a cache key includes: empty when no person is bound or the mask narrows nothing."""
    mask = request_mask(state, role_id)
    return "" if mask is None else mask.hash


def govern_for_request(governance: Any, state: Any, role_id: str) -> Any:
    """``governance`` (a per-read copy) narrowed to the bound person's mask over ``role_id``."""
    from provisa.compiler.entitlement_rule import narrow_governance  # noqa: PLC0415

    return narrow_governance(governance, request_mask(state, role_id))
