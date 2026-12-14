# Copyright (c) 2026 Kenneth Stott
# Canary: 05dbf67e-4e7c-4147-8253-65b43df824c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a connection signed in under, held against the control plane before each statement
(REQ-2404).

HTTP, gRPC, Flight and MCP authenticate each call. A pgwire or Bolt connection signs in once and
lives for hours, so it keeps a :class:`Standing`: the access stamps as they were BEFORE its
credential was checked, and the moment the first grant or token it rests on ends by itself. Before
each statement :meth:`Standing.holds` compares them with the worker's readings in memory
(``provisa/auth/access_watch.py``). When one differs the connection resolves what it signed in with
again (:func:`again`): unchanged, it goes on; holding other roles, it acts as those; with the
account, token, membership or role gone, it ends.

A statement already running finishes under the rights it began with. What only an external identity
provider knows (an account disabled there, a role claim changed there) moves no stamp here and is
read at the next sign-in."""

# Requirements: REQ-2404, REQ-1263, REQ-2266

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlalchemy.exc as sa_exc

from provisa.auth import access_watch
from provisa.core.database import PoolBusy

if TYPE_CHECKING:
    from provisa._encoders.token import Reading
    from provisa.auth.held_assignments import SignIn
    from provisa.auth.models import AuthIdentity

#: The providers whose accounts are Provisa's own: a write here ends one.
_OWN_ACCOUNTS = frozenset({"basic", "simple"})


class SignInEnded(PermissionError):
    """What a connection signed in with no longer signs in, or holds no role it acts as. Says
    nothing of why: the client is told no more than any refused caller."""

    def __init__(self) -> None:
        from provisa.security.role_probe import NOT_PERMITTED

        super().__init__(NOT_PERMITTED)


class Standing:
    """One sign-in's access stamps and its own end."""

    def __init__(self, state: Any) -> None:
        """Read before the credential is checked: a write made meanwhile then differs from it.
        :class:`access_watch.Unconfirmed` when the stamps cannot be read."""
        from provisa.auth.held_assignments import root_org_id

        self._state = state
        self._watch = access_watch.of(state)
        self._home = root_org_id(state)
        self._planes = self._watch.planes(self._home, self._home)
        reading = self._watch.reading(self._planes)
        self._platform, self._at_home, self._org = reading.platform, reading.home, reading.org
        self._rules: int = state.auth_reconfig_generation
        self._ends: int | None = None

    def in_org(self, org_id: str) -> None:
        """The roles are read in ``org_id``: called before they are."""
        self._planes = self._watch.planes(self._home, org_id)
        self._org = self._watch.reading(self._planes).org

    def until(self, sign_in: SignIn, identity: AuthIdentity) -> None:
        """The end no write announces: the first of the grants' and a personal access token's."""
        ends = [] if sign_in.ends is None else [int(sign_in.ends.timestamp())]
        if identity.credential == "pat":
            assert identity.proven_until is not None  # auth.pat says when each token ends
            ends.append(identity.proven_until)
        self._ends = min(ends) if ends else None

    def holds(self) -> bool:
        """Whether nothing it rests on changed. :class:`access_watch.Unconfirmed` when this worker
        cannot say."""
        now: Reading = self._watch.reading(self._planes)
        return (
            (now.platform, now.home, now.org) == (self._platform, self._at_home, self._org)
            and self._state.auth_reconfig_generation == self._rules
            # By whichever clock is later, as a kept principal's end is judged.
            and (self._ends is None or max(now.at, int(time.time())) < self._ends)
        )


def begin(state: Any) -> Standing | None:
    """The standing of a connection about to sign in. None with no control plane bound: nothing
    then records a grant, membership, account or token, so none can change."""
    return None if state.admin_db is None else Standing(state)


@dataclass(frozen=True)
class Renewed:
    """What a connection's sign-in stands for now."""

    standing: Standing
    identity: AuthIdentity
    sign_in: SignIn


async def again(
    state: Any,
    identity: AuthIdentity,
    *,
    org_id: str | None,
    roles_in: str | None,
    transport: str,
) -> Renewed:
    """:func:`_resolved`; :class:`access_watch.Unconfirmed` when the control plane cannot be read:
    the connection is refused the statement, and stays."""
    try:
        return await _resolved(
            state, identity, org_id=org_id, roles_in=roles_in, transport=transport
        )
    except (sa_exc.SQLAlchemyError, PoolBusy) as exc:
        raise access_watch.Unconfirmed from exc


async def _resolved(
    state: Any,
    identity: AuthIdentity,
    *,
    org_id: str | None,
    roles_in: str | None,
    transport: str,
) -> Renewed:
    """Resolve the sign-in ``identity`` came of as it stands now, for a connection bound to
    ``org_id`` (None: to no org yet) whose roles are read in ``roles_in`` (None: the
    deployment's). :class:`SignInEnded` when it stands no more."""
    from provisa.api.org_resolve import OrgResolutionError, resolve_session_org
    from provisa.auth.held_assignments import may_act_cross_org, sign_in
    from provisa.security import role_probe

    standing = Standing(state)
    if roles_in is not None:
        standing.in_org(roles_in)
    if state.auth_config is None:
        raise SignInEnded  # the deployment no longer signs anyone in
    identity = await _identity_now(state, identity)
    if org_id is not None and state.multitenancy:
        try:
            await resolve_session_org(
                state,
                user_id=identity.user_id,
                can_act_any_org=await may_act_cross_org(state, identity),
                requested_org=org_id,
                credential_org=identity.active_org_id,
            )
        except OrgResolutionError as gone:
            raise SignInEnded from gone
    if await role_probe.suspended(identity, org_id, transport):  # REQ-2076
        raise SignInEnded
    try:
        holds = await sign_in(state, identity, roles_in)
    except PermissionError as gone:
        raise SignInEnded from gone
    standing.until(holds, identity)
    return Renewed(standing, identity, holds)


async def _identity_now(state: Any, identity: AuthIdentity) -> AuthIdentity:
    """``identity`` read again where Provisa holds it: a personal access token's row, or an account
    of the deployment's own."""
    if identity.credential == "pat":
        from provisa.auth.pat import PersonalAccessTokenStore, TokenRefused

        assert identity.credential_id is not None  # a token is known by its hash
        try:
            return await PersonalAccessTokenStore(state.admin_db).by_hash(identity.credential_id)
        except TokenRefused as gone:
            raise SignInEnded from gone
    from provisa.auth.wiring import build_auth_provider

    provider = build_auth_provider(state.auth_config, admin_pool=state.admin_db)
    if provider.provider_name not in _OWN_ACCOUNTS:
        return identity
    try:
        return await provider.reread(identity)
    except ValueError as gone:
        # A provider raises ValueError for an account that no longer signs in, as sign-in does.
        raise SignInEnded from gone
