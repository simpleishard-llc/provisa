# Copyright (c) 2026 Kenneth Stott
# Canary: 9a3f6c21-7e48-4b15-8d02-c6e1b5f7a943
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A client-started sink or subscription stream ends with its owner's role (REQ-812).

The owner is the principal whose request started it, and the roles that request acted as. Each is
re-read from where every sign-in's roles are read (``provisa.auth.held_assignments``) at most every
:data:`RECHECK` while it runs -- before the next change is served and while no change comes -- so a
role removed in the control plane, expired (REQ-2077), or dropped from a token's scopes ends it on
whichever process of whichever node it runs on. Nothing has to be told: the control plane is read.

Wherever the roles are held, the sign-in is read again too (:func:`_sign_in_now`), for its
entitlement lists and, where the roles are the sign-in's own claims (``auth.assignments_source:
claims``), for the roles, which ``held_assignments`` then does not read again: a provider that can
say what the identity holds now (``AuthProvider.rereads``: basic, simple, LDAP, Firebase) is asked;
one that cannot (OAuth/OIDC, Keycloak, SAML: a signed token or assertion, with no back channel to
ask again) is trusted only until the sign-in's credential ends. Whichever it is, once that
credential has ended the sink or stream ends, as an open pgwire or Bolt connection does. A sign-in
of the deployment's own account (REQ-125) is no provider's: it holds while the account is the
deployment's own, until its session ends (:func:`_own_now`).
The groups a directory holds for its subject (``auth.directory``, REQ-2440) are asked for again
meanwhile: an account that no longer signs in ends it (:class:`OwnerRoleLost`), and so does a
source that cannot be asked. A personal access token is read again wherever the roles are held,
with what its owner's identity provider gives them now (:func:`_token_now`, REQ-1263).

What is asked again may name other entitlement lists than the request carried (REQ-2219). The reads
of a sink or stream are made as its :class:`ReadsAs`, which the same check brings up to date: the
next read is narrowed by the lists held now, and a row rule compares the attributes the person has
now (REQ-1382).
"""

# Requirements: REQ-812, REQ-1263, REQ-2440, REQ-1382

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from provisa.core.request_context import current_session_vars
from provisa.entitlements.lists import idp_lists_hash, parse_idp_entitlements
from provisa.entitlements.runtime import bound_request, bound_request_scope

# How long a sink or stream may run on a role check: the most a removed role is outlived by.
RECHECK = 30.0

T = TypeVar("T")


class OwnerRightEnded(PermissionError):
    """The right a sink or stream was started under has ended; ``code`` and ``params`` tell the
    client why."""

    code: str
    params: dict[str, str]


class OwnerRoleLost(OwnerRightEnded):
    """The principal that started a sink or stream no longer holds the role it acts as."""

    code = "subscribe.owner_role_lost"

    def __init__(self, roles: tuple[str, ...]) -> None:
        named = ", ".join(roles)
        super().__init__(
            f"The subscription ended: its owner no longer holds the role it was started under ({named})"
        )
        self.roles = roles
        self.params = {"roles": named}


class OwnerSignInExpired(OwnerRightEnded):
    """The sign-in a sink or stream was started under expired, and only a new one says what the
    identity holds now: its provider cannot be asked, or its token says what the account does not
    hold (REQ-2440)."""

    code = "subscribe.owner_sign_in_expired"

    def __init__(self) -> None:
        super().__init__(
            "The subscription ended: the sign-in it was started under has expired; "
            "sign in again and start it again"
        )
        self.params = {}


def _now() -> float:
    """The wall clock a token's ``exp`` is read against."""
    return time.time()


@dataclass(frozen=True)
class Owner:
    """Who started a sink or stream: the identity, the org it was bound to and the roles it acts
    as (a meta-role's members, else the one role), with the derived roles (REQ-2057) a meta-role was
    named with."""

    identity: Any
    org_id: str | None
    roles: tuple[str, ...]
    derived: tuple[str, ...] = ()

    @property
    def user_id(self) -> str:
        return self.identity.user_id


def owner_of(raw_request: Any, state: Any, role_id: str) -> Owner:
    """The owner of what ``raw_request`` starts, acting as ``role_id``. The auth middleware sets the
    identity and the bound org on every request, secured or not."""
    from provisa.security.meta_role import acting_roles, is_meta_role_id

    return Owner(
        identity=raw_request.state.identity,
        org_id=raw_request.state.active_org_id,
        roles=acting_roles(state, role_id),
        # Read now: the meta-role is dropped at a model reload once no request has named it lately.
        derived=state.meta_qualifiers[role_id] if is_meta_role_id(role_id) else (),
    )


class ReadsAs:  # REQ-2219, REQ-2440
    """The person bound to the request that starts a sink or stream, whose entitlement lists narrow
    each of its reads and whose attributes its row rules compare. Held rather than left to the context: a read waiting for changes runs in the
    context of when it began, which the check cannot reach."""

    def __init__(self) -> None:
        self._person = bound_request()
        self._session_vars = current_session_vars.get()

    def now(self, identity: Any, attributes: Mapping[str, str]) -> None:
        """The lists are ``identity``'s, and the attributes ``attributes``, from the next read
        on."""
        from provisa.auth.derived_roles import principal_session_vars

        role_id = self._session_vars.get("role")
        self._session_vars = principal_session_vars(identity.user_id, attributes, role_id)
        if self._person is not None:
            lists = parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)
            self._person = replace(self._person, idp=lists, idp_hash=idp_lists_hash(lists))

    @contextmanager
    def scope(self) -> Iterator[None]:
        """Bind the person for one read."""
        from provisa.auth.derived_roles import session_vars_scope

        with session_vars_scope(self._session_vars), bound_request_scope(self._person):
            yield


async def holds(state: Any, owner: Owner, reads: ReadsAs | None = None) -> bool:
    """Whether ``owner`` still holds every role it acts as; ``reads`` is made by the lists and
    attributes the sign-in has now, where it was asked again."""
    from provisa.auth.bearer import auth_active

    if not auth_active(state, "subscriptions"):
        # REQ-535: with no auth provider every request is the anonymous dev principal acting as the
        # roles its own request names; no assignment grants them, so none can be taken away.
        return True
    from provisa.auth.held_assignments import held_assignments, token_scopes

    identity = owner.identity
    if token_scopes(identity) is not None:
        identity = await _token_now(state, owner)
    else:
        # Wherever the roles are held, as an open connection reads it (provisa.auth.standing): the
        # claims are the sign-in's, and REQ-2440 the provider that can be asked, and the directory,
        # hold the lists.
        identity = await _sign_in_now(state, owner)
    held = {a.role_id for a in await held_assignments(state, identity, owner.org_id)}
    if not set(owner.roles) <= held:
        return False
    if reads is not None and identity is not owner.identity:
        from provisa.auth.derived_roles import principal_of

        attributes, derived = principal_of(state, identity)
        if not set(owner.derived) <= derived.keys():
            return False
        reads.now(identity, attributes)
    return True


def _provider(state: Any) -> Any:
    from provisa.auth.wiring import build_auth_provider

    return build_auth_provider(state.auth_config, admin_pool=getattr(state, "admin_db", None))


async def _token_now(state: Any, owner: Owner) -> Any:  # REQ-1263
    """The personal access token ``owner`` started with, as it and its owner's sign-in stand now.
    One refused now, or whose owner no longer signs in, holds no role (:class:`OwnerRoleLost`);
    one that waits for its owner to sign in ends by that name (:class:`OwnerSignInExpired`)."""
    from provisa.auth.models import OwnerListsUnread
    from provisa.auth.pat import PersonalAccessTokenStore, TokenRefused

    try:
        token = await PersonalAccessTokenStore(state.admin_db).by_hash(owner.identity.credential_id)
        return await _provider(state).with_owner_lists(token)
    except OwnerListsUnread as unread:
        raise OwnerSignInExpired() from unread
    except (TokenRefused, ValueError) as gone:
        raise OwnerRoleLost(owner.roles) from gone


async def _asked_again(provider: Any, owner: Owner) -> Any:
    """``owner``'s identity as its provider and the directory hold it now. An account that no longer
    signs in holds no role (:class:`OwnerRoleLost`); one whose token says what it does not hold must
    sign in again (:class:`OwnerSignInExpired`)."""
    from provisa.auth.models import SignInAgain

    try:
        return await provider.ask_again(owner.identity)
    except SignInAgain as outdated:
        raise OwnerSignInExpired() from outdated
    except ValueError as gone:
        # A provider raises ValueError for an account that no longer signs in, as sign-in does.
        raise OwnerRoleLost(owner.roles) from gone


async def _sign_in_now(state: Any, owner: Owner) -> Any:
    """``owner``'s identity as its sign-in stands now: a sign-in of the deployment's own account as
    :func:`_own_now` holds it, any other as :func:`_account_now` reads it."""
    from provisa.auth.superuser import signed_in_as_the_deployments_own

    if signed_in_as_the_deployments_own(owner.identity):
        return _own_now(state, owner)
    return await _account_now(state, owner)


def _unexpired(identity: Any) -> None:
    """:class:`OwnerSignInExpired` once the credential ``identity`` signed in with has ended, as an
    open connection ends then (provisa.auth.standing). None: the credential has no end of its own
    (a password)."""
    if identity.credential_ends is not None and _now() >= identity.credential_ends:
        raise OwnerSignInExpired()


def _own_now(state: Any, owner: Owner) -> Any:  # REQ-125, REQ-2290
    """``owner``'s sign-in of the deployment's own account, which no provider holds: held while the
    account is still the deployment's own (else :class:`OwnerRoleLost`), until its session ends."""
    from provisa.auth.superuser import is_the_deployments_own

    identity = owner.identity
    if not is_the_deployments_own(identity.user_id, state.auth_config.get("superuser")):
        raise OwnerRoleLost(owner.roles)
    _unexpired(identity)
    return identity


async def _account_now(state: Any, owner: Owner) -> Any:
    """``owner``'s identity as the provider that signed it in holds it now, until its credential
    ends (:class:`OwnerSignInExpired`): read again from a provider that can be asked; else the
    identity it signed in with, the directory its groups came of asked again. An account its
    provider no longer signs in holds no role (:class:`OwnerRoleLost`)."""
    identity = owner.identity
    _unexpired(identity)
    provider = _provider(state)
    if provider.rereads:
        return await _asked_again(provider, owner)
    if state.auth_config.get("directory") or identity.before_directory:
        # REQ-2440: the token cannot be asked again; the directory its groups came of can.
        return await _asked_again(provider, owner)
    return identity


async def ensure_held(state: Any, owner: Owner, reads: ReadsAs | None = None) -> None:
    """Raise :class:`OwnerRoleLost` unless ``owner`` still holds every role it acts as, or
    :class:`OwnerSignInExpired` once a sign-in that cannot be read again has expired. ``reads`` as
    for :func:`holds`."""
    if not await holds(state, owner, reads):
        raise OwnerRoleLost(owner.roles)


async def bounded_by_owner(
    changes: AsyncIterator[T],
    check: Callable[[], Awaitable[None]],
    every: float | None = None,
) -> AsyncGenerator[T, None]:
    """``changes``, while ``check`` passes; what it raises (:func:`ensure_held`'s
    :class:`OwnerRoleLost`) ends the iteration.

    ``check`` runs at most once per ``every`` seconds, before a change is passed on and while none
    arrives, so a sink or stream with no changes ends as surely as a busy one. ``every`` unset is
    :data:`RECHECK`."""
    period = RECHECK if every is None else every
    iterator = changes.__aiter__()
    pending: asyncio.Future[T] = asyncio.ensure_future(iterator.__anext__())
    checked = time.monotonic()
    try:
        while True:
            wait = max(0.0, period - (time.monotonic() - checked))
            done, _ = await asyncio.wait({pending}, timeout=wait)
            if time.monotonic() - checked >= period:
                await check()
                checked = time.monotonic()
            if not done:
                continue
            try:
                item = pending.result()
            except StopAsyncIteration:
                return
            yield item
            pending = asyncio.ensure_future(iterator.__anext__())
    finally:
        if not pending.done():
            pending.cancel()
            try:
                await pending
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
