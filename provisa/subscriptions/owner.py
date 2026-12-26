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
re-read from where every sign-in's roles are read (``provisa.auth.held_assignments``, and where
the roles are the sign-in's claims the role they map to, REQ-120) at most every :data:`RECHECK`
while it runs -- before the next change is served and while no change comes -- so a
role removed in the control plane, expired (REQ-2077), or dropped from a token's scopes ends it on
whichever process of whichever node it runs on. Nothing has to be told: the control plane is read.

Wherever the roles are held (``auth.assignments_source``), the sign-in is read again too
(:func:`_sign_in_now`), as an open pgwire or Bolt connection reads it (``provisa.auth.standing``):
for its entitlement lists and attributes and, where the roles are its own claims, for the roles. A
provider that can say what the identity holds now (``AuthProvider.rereads``: basic, simple, LDAP,
Firebase) is asked; one that cannot (OAuth/OIDC, Keycloak, SAML: a signed token or assertion, with
no back channel to ask again) is trusted only until the sign-in's token expires, and then the sink
or stream ends. The groups a directory holds for its subject (``auth.directory``, REQ-2440) are
asked for again meanwhile. A provider or directory that cannot be asked ends it
(:class:`OwnerNotAsked`): what the owner holds is unknown. A personal access token is read again
wherever the roles are held, with what its owner's identity provider gives them now
(:func:`_token_now`, REQ-1263).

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

# How long a sink or stream may run on a role check: the most a removed role is outlived by. The
# 5 seconds within which an access change holds (REQ-2404), on which an open connection asks an
# outside directory again (provisa.auth.standing._ASK_AGAIN_S, REQ-2440).
RECHECK = 5.0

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


class OwnerNotAsked(OwnerRightEnded):  # REQ-2440
    """What the owner of a sink or stream holds cannot be told: the provider or directory that
    holds its account could not be asked. An open connection is refused its statement then; a sink
    or stream has none to refuse, and ends."""

    code = "subscribe.owner_not_asked"

    def __init__(self) -> None:
        from provisa.auth.models import DIRECTORY_NOT_ASKED

        super().__init__(f"The subscription ended: {DIRECTORY_NOT_ASKED}")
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
    from provisa.auth.role_mapping import resolve_role
    from provisa.core.assignments_source import CLAIMS

    identity = owner.identity
    if token_scopes(identity) is not None:
        identity = await _token_now(state, owner)
    else:
        # Wherever the roles are held, as an open connection reads it (provisa.auth.standing): the
        # claims are the sign-in's, and REQ-2440 the provider that can be asked, and the directory,
        # hold the lists.
        identity = await _sign_in_now(state, owner)
    held = {a.role_id for a in await held_assignments(state, identity, owner.org_id)}
    auth = state.auth_config
    # The default is held_assignments' own: the source every sign-in's roles are read from.
    if token_scopes(identity) is None and auth.get("assignments_source", CLAIMS) == CLAIMS:
        # REQ-120: where the claims are the roles, the role they map to is held, as the HTTP
        # request that started it was let act as it; "analyst" is the configuration's own default
        # for an unset default_role (AuthConfig.default_role), the one HTTP reads
        # (provisa.auth.wiring).
        held.add(
            resolve_role(
                identity, auth.get("role_mapping", []), auth.get("default_role", "analyst")
            )
        )
    if not set(owner.roles) <= held:
        return False
    if reads is not None:
        # REQ-1382: the attributes the org records for the person now, whether or not the sign-in
        # was read again.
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
    sign in again (:class:`OwnerSignInExpired`); one whose provider or directory cannot be asked
    ends it (:class:`OwnerNotAsked`)."""
    from provisa.auth.models import DirectoryUnreachable, SignInAgain

    try:
        return await provider.ask_again(owner.identity)
    except DirectoryUnreachable as down:
        raise OwnerNotAsked() from down
    except SignInAgain as outdated:
        raise OwnerSignInExpired() from outdated
    except ValueError as gone:
        # A provider raises ValueError for an account that no longer signs in, as sign-in does.
        raise OwnerRoleLost(owner.roles) from gone


async def _sign_in_now(state: Any, owner: Owner) -> Any:
    """``owner``'s identity as its sign-in stands now, where its roles are its claims: read again
    from a provider that can be asked; else the identity it signed in with, until its token's
    ``exp``, after which :class:`OwnerSignInExpired`. An account its provider no longer signs in
    holds no role (:class:`OwnerRoleLost`)."""
    identity = owner.identity
    if "superuser" in identity.raw_claims:
        # REQ-125: the break-glass identity is no provider's: its roles are the configuration's,
        # held while the configured superuser is this account.
        from provisa.auth.superuser import resolve_superuser_config

        configured = resolve_superuser_config(state.auth_config.get("superuser"))
        if configured is None or configured["username"] != identity.user_id:
            raise OwnerRoleLost(owner.roles)
        return identity
    provider = _provider(state)
    if provider.rereads:
        return await _asked_again(provider, owner)
    # The credential's own end, as an open connection reads it (provisa.auth.standing); None: it
    # has none.
    if identity.credential_ends is not None and _now() >= identity.credential_ends:
        raise OwnerSignInExpired()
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
