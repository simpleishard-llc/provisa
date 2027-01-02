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
credential was checked, when that credential ends, and when the first grant it rests on does. Before
each statement :meth:`Standing.holds` compares them with the worker's readings in memory
(``provisa/auth/access_watch.py``). When one differs the connection resolves what it signed in with
again (:func:`again`): unchanged, it goes on; holding other roles, it acts as those; with the
account, token, membership or role gone, it ends. Once the credential's own end has passed it ends
too, naming the expiry (:class:`SignInExpired`), as a transport that checks the credential on each
request refuses it then.

It is served one environment, picked at sign-in by HTTP's rule for a request naming none
(``provisa/api/env_routing.py``), and is held to it as HTTP holds a request (REQ-1523): each
statement served by an environment other than prod reads its row (:func:`admit_statement`), so
once its expiry passes -- whoever wrote it, and whenever -- or it is deleted, the connection ends
(:class:`EnvironmentEnded`); a moved stamp finds the member pinned to another and ends it too. And
as each HTTP request does, each statement renews an idle expiry (REQ-1600): a session in use keeps
its environment.

A statement already running finishes under the rights it began with. An account an outside directory
holds (LDAP, Firebase), or whose groups one does (REQ-2440), a personal access token's owner's
included, moves no stamp here when it changes there: the directory is asked again (:func:`again`)
by the first statement once 5 seconds have passed since it was last asked, the
5 seconds within which an access change holds. One it cannot be asked refuses the statement and
keeps the connection, as a control plane that cannot be read does. What it
answers is what a new sign-in would be given, no more and no less (``AuthProvider.ask_again``); a
Firebase token that says what the account does not hold ends the connection
(:class:`SignInOutdated`). What only an issuer's signed token says (OIDC, SAML) cannot be asked
again; it holds until the token ends."""

# Requirements: REQ-2404, REQ-1263, REQ-2266, REQ-1523, REQ-1600, REQ-2440, REQ-2219

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy.exc as sa_exc

from provisa.auth import access_watch
from provisa.core import request_deadline
from provisa.core.database import PoolBusy
from provisa.core.environments import PROD
from provisa.core.request_context import active_env, reset_current_org, set_current_org

if TYPE_CHECKING:
    from provisa._encoders.token import Planes, Reading, Watch
    from provisa.auth.held_assignments import SignIn
    from provisa.auth.models import AuthIdentity

#: The providers whose accounts an outside directory holds and answers for again (REQ-812): a
#: change there moves no stamp here, so it is asked again on a clock.
_OUTSIDE_ACCOUNTS = frozenset({"ldap", "firebase"})

#: How long an outside directory's answer holds: an access change holds within 5 seconds
#: (REQ-2404).
_ASK_AGAIN_S = 5.0

#: The longest a statement waits for this worker to load a model another process changed.
_LOAD_WAIT_S = 5.0


class SignInEnded(PermissionError):
    """What a connection signed in with no longer signs in, or holds no role it acts as. Says
    nothing of why: the client is told no more than any refused caller."""

    sqlstate = "42501"

    def __init__(self, message: str | None = None) -> None:
        from provisa.security.role_probe import NOT_PERMITTED

        super().__init__(NOT_PERMITTED if message is None else message)


class SignInExpired(SignInEnded):
    """The credential a connection signed in with has passed its own end."""

    sqlstate = "28000"

    def __init__(
        self,
        message: str = "the credential this connection signed in with has expired; sign in again",
    ) -> None:
        super().__init__(message)


class SignInOutdated(SignInExpired):  # REQ-2440
    """The credential a connection signed in with says of the account what it does not hold."""

    def __init__(self) -> None:
        super().__init__(
            "the account no longer holds what this connection signed in with; sign in again"
        )


class EnvironmentEnded(SignInEnded):
    """The environment a connection is served by serves it no more: expired, deleted, or the member
    is pinned to another (REQ-1523). The client is told so, as HTTP tells a request."""

    sqlstate = "28000"


@dataclass(frozen=True)
class Terms:
    """What a sign-in rests on, for what answers its statements without Python (REQ-2404,
    ``rust/ops/http_graphql/src/lent.rs``): :meth:`Standing.holds`, as it can be looked at there. It
    says no more than that nothing changed; whatever has is judged by :meth:`Standing.holds`."""

    #: Where the access stamps are read, whose they are, and the platform's, the home org's and the
    #: org's as they were. None where no control plane is bound.
    access: tuple[Watch, Planes, int, int, int] | None
    #: When the first of what it rests on ends, in seconds since 1970.
    ends: int | None
    #: How long an outside directory's last answer still holds, in seconds.
    asked_s: float | None


class Standing:
    """One sign-in's own end, and when an outside directory that holds its account was asked. All
    there is to a sign-in where no control plane is bound: nothing then records a grant,
    membership, account or token, so none can change here."""

    def __init__(self) -> None:
        """Taken before the credential is checked: the directory is asked after this instant."""
        self._credential_ends: int | None = None
        # Whether an outside directory holds the accounts signed in: set by begin. A standing made
        # for no account (a minted call token's) has none to ask.
        self._outside = False
        self._asked_at = time.monotonic()
        self._asks_outside = False
        self._again_at: int | None = None

    def presented(self, identity: AuthIdentity) -> None:
        """The credential the connection signed in with: called once it is checked."""
        self._credential_ends = identity.credential_ends
        if identity.directory_asked_at is not None:
            # REQ-2440: a kept answer has aged already, and its age counts toward the 5 seconds.
            self._asked_at = min(self._asked_at, identity.directory_asked_at)
        # A personal access token's row is watched like any write here, but it reads no more than
        # its owner (REQ-1263): a directory that holds the owner's account is asked again too, and
        # the end of the owner's last sign-in, where that is all there is, has it resolved again.
        self._asks_outside = self._outside
        self._again_at = identity.proven_until if identity.credential == "pat" else None

    def in_org(self, org_id: str, env: str) -> None:
        """The roles are read in ``env`` of ``org_id``: called before they are."""

    def until(self, sign_in: SignIn) -> None:
        """What the roles read came to."""

    def serves(self, ends: datetime | None) -> None:
        """The instant the environment the connection is served by expires (None: never). With no
        control plane bound there is no environment but prod, which never does."""

    def holds(self) -> bool:
        """Whether nothing it rests on changed, an outside directory's answer included.
        :class:`SignInExpired` once its credential ended; :class:`access_watch.Unconfirmed` when
        this worker cannot say."""
        now = int(time.time())
        self._unexpired(now)
        if self._again_at is not None and now >= self._again_at:
            return False
        return not self._asks_outside or time.monotonic() - self._asked_at < _ASK_AGAIN_S

    def terms(self) -> Terms | None:
        """What it rests on, just found to hold; None when only Python can look at it."""
        asked_s = None
        if self._asks_outside:
            asked_s = self._asked_at + _ASK_AGAIN_S - time.monotonic()
        return Terms(None, _first(self._credential_ends, self._again_at), asked_s)

    def _unexpired(self, now: int) -> None:
        if self._credential_ends is not None and now >= self._credential_ends:
            raise SignInExpired


class _Watched(Standing):
    """One sign-in's access stamps too."""

    def __init__(self, state: Any) -> None:
        """Read before the credential is checked: a write made meanwhile then differs from it.
        :class:`access_watch.Unconfirmed` when the stamps cannot be read."""
        from provisa.auth.held_assignments import root_org_id

        super().__init__()
        self._state = state
        self._watch = access_watch.of(state)
        self._home = root_org_id(state)
        self._planes = self._watch.planes(self._home, self._home)
        reading = self._watch.reading(self._planes)
        self._platform, self._at_home, self._org = reading.platform, reading.home, reading.org
        self._rules: int = state.auth_reconfig_generation
        self._env_planes: Planes | None = None
        self._at_env: int | None = None
        self._ends: int | None = None
        self._env_ends: int | None = None

    def in_org(self, org_id: str, env: str) -> None:
        # REQ-1602: a pinned or sandbox environment holds its members' assignments in its own
        # schema, so a grant revoked there moves that schema's stamp, not prod's.
        self._planes = self._watch.planes(self._home, org_id)
        self._org = self._watch.reading(self._planes).org
        self._env_planes = None if env == PROD else self._watch.env_planes(org_id, env)
        self._at_env = None if self._env_planes is None else self._env(self._env_planes)

    def _env(self, planes: Planes) -> int:
        """The access stamp of the environment's own schema."""
        return self._watch.reading(planes).org

    def until(self, sign_in: SignIn) -> None:
        # No write announces the end of a grant given for a time.
        self._ends = None if sign_in.ends is None else int(sign_in.ends.timestamp())

    def serves(self, ends: datetime | None) -> None:
        # No write announces an environment's expiry either (REQ-1523). Passed, the environment is
        # resolved again (again): an idle expiry being used has moved on, any other ends it.
        self._env_ends = None if ends is None else int(ends.timestamp())

    def holds(self) -> bool:
        asked = super().holds()
        now: Reading = self._watch.reading(self._planes)
        # By whichever clock is later, as a kept principal's end is judged.
        self._unexpired(now.at)
        at = max(now.at, int(time.time()))
        return (
            asked
            and (now.platform, now.home, now.org) == (self._platform, self._at_home, self._org)
            and (self._env_planes is None or self._env(self._env_planes) == self._at_env)
            and self._state.auth_reconfig_generation == self._rules
            and (self._ends is None or at < self._ends)
            and (self._env_ends is None or at < self._env_ends)
        )

    def terms(self) -> Terms | None:
        own = super().terms()
        # An environment's row is read for each statement (admit_statement). A change of the
        # authentication rules moves the model's number (auth.wiring.bind_auth_config), which is
        # looked at with these.
        if own is None or self._env_planes is not None:
            return None
        if self._state.auth_reconfig_generation != self._rules:
            return None
        access = (self._watch.stamps, self._planes, self._platform, self._at_home, self._org)
        return Terms(access, _first(own.ends, self._ends, self._env_ends), own.asked_s)


def _first(*ends: int | None) -> int | None:
    return min((end for end in ends if end is not None), default=None)


class ReachInForce:
    """What a connection's person reads by beside the roles acted as, as it was when last looked
    at: the entitlement lists (REQ-2219) and the attributes a row rule compares (REQ-1382). What a
    connection still has open was read under those."""

    def __init__(self) -> None:
        self._read_from: tuple[Any, ...] = ()
        self._until: datetime | None = None
        self._lists: Mapping[str, Any] = {}
        self._attributes: Mapping[str, str] | None = None  # None: not looked at yet

    @property
    def ends(self) -> int | None:
        """When the first entry of the lists ends by its own date, in seconds since 1970. Each other
        change of what is compared here moves the model's number (``model_epochs``)."""
        return None if self._until is None else int(self._until.timestamp())

    def moved(self, state: Any, identity: AuthIdentity, role_ids: Iterable[str]) -> bool:
        """Whether the person's attributes, or the lists of any role looked at before and acted
        as still, are others now. Read in the org and environment the connection is served by, in
        memory. It holds for every list and attribute: the identity provider's, those Provisa
        holds, which move no access stamp, and an entry whose own date has passed."""
        from provisa.auth.attributes import TOKEN_CLAIMS
        from provisa.auth.derived_roles import principal_of
        from provisa.entitlements import runtime
        from provisa.entitlements.lists import EntitlementClaimError, parse_idp_entitlements

        held = runtime.held_of(state, identity.user_id)
        roles = {role_id: state.roles.get(role_id) for role_id in role_ids}
        now = datetime.now(UTC)
        recorded = state.user_attributes.get(identity.user_id)  # None: the org records none
        read_from = (identity, recorded, held, *roles, *roles.values())
        if (
            len(read_from) == len(self._read_from)
            and all(a is b for a, b in zip(read_from, self._read_from, strict=True))
            and (self._until is None or now < self._until)
        ):
            return False
        lists: dict[str, Any]
        try:
            idp = parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)
        except EntitlementClaimError as unread:
            # Lists that cannot be read are none it read under before; each statement is refused
            # for them where it binds them.
            lists = dict.fromkeys(roles, str(unread))
        else:
            lists = {
                role_id: runtime.role_lists(role, role_id, idp, held, now)
                for role_id, role in roles.items()
                if role is not None  # a qualifier with no record of its own has no lists
            }
        bound, _derived = principal_of(state, identity)
        # What a token says of itself is the sign-in's alone: the account read again has none of it.
        attributes = {name: value for name, value in bound.items() if name not in TOKEN_CLAIMS}
        others = self._attributes is not None and self._attributes != attributes
        self._attributes = attributes
        before, self._lists = self._lists, lists
        self._read_from = read_from
        self._until = min((r.ends_at for r in held.expiries if r.ends_at > now), default=None)
        return others or any(
            before[role_id] != lists[role_id] for role_id in before.keys() & lists.keys()
        )


async def admit_statement(state: Any, standing: Standing, org_id: str, env: str) -> None:
    """Admit one statement of a connection served ``env`` of ``org_id`` as HTTP admits a request
    served it (REQ-1523, REQ-1600): :class:`EnvironmentEnded` once the environment is deleted or
    its expiry has passed; being used, its idle expiry is renewed. ``standing`` is held to the
    expiry read. :class:`access_watch.Unconfirmed` when the control plane cannot be read: the
    connection is refused the statement, and stays."""
    from provisa.api.env_routing import EnvironmentRefused, admit_served_env

    try:
        standing.serves(await admit_served_env(state.admin_db, org_id, env))
    except EnvironmentRefused as gone:
        raise EnvironmentEnded(str(gone)) from gone
    except (sa_exc.SQLAlchemyError, PoolBusy) as exc:
        raise access_watch.Unconfirmed from exc


def begin(state: Any) -> Standing:
    """The standing of a connection about to sign in."""
    began = Standing() if state.admin_db is None else _Watched(state)
    # REQ-2440: a token's subject may have its groups in a directory of the deployment's.
    began._outside = state.auth_config["provider"] in _OUTSIDE_ACCOUNTS or bool(
        state.auth_config.get("directory")
    )
    return began


@dataclass(frozen=True)
class Renewed:
    """What a connection's sign-in stands for now."""

    standing: Standing
    identity: AuthIdentity
    sign_in: SignIn | None  # None: it has opened no org yet, so no role of it was read


async def again(
    state: Any,
    identity: AuthIdentity,
    *,
    org_id: str | None,
    roles_in: str | None,
    transport: str,
    env: str | None = None,
) -> Renewed:
    """:func:`_resolved`; :class:`access_watch.Unconfirmed` when the control plane, or the outside
    directory that holds the account, cannot be read: the connection is refused the statement, and
    stays."""
    from provisa.auth.models import DirectoryUnreachable

    try:
        return await _resolved(
            state, identity, org_id=org_id, roles_in=roles_in, transport=transport, env=env
        )
    except (sa_exc.SQLAlchemyError, PoolBusy, DirectoryUnreachable) as exc:
        raise access_watch.Unconfirmed from exc


async def _resolved(
    state: Any,
    identity: AuthIdentity,
    *,
    org_id: str | None,
    roles_in: str | None,
    transport: str,
    env: str | None,
) -> Renewed:
    """Resolve the sign-in ``identity`` came of as it stands now, for a connection bound to
    ``org_id`` (None: to no org yet) and served ``env`` of it (None: none yet), whose roles are read
    in ``roles_in`` (None: in no org yet, and none is read). :class:`SignInEnded` when it stands no
    more; :class:`EnvironmentEnded` when ``env`` serves it no more."""
    from provisa.api.env_routing import EnvironmentRefused, still_serves
    from provisa.api.org_resolve import OrgResolutionError, resolve_session_org
    from provisa.auth.held_assignments import may_act_cross_org, sign_in
    from provisa.security import role_probe

    standing = begin(state)
    if roles_in is not None:
        # Read in the environment the caller bound for them, where held_assignments reads them.
        standing.in_org(roles_in, active_env())
    if state.auth_config is None:
        raise SignInEnded  # the deployment no longer signs anyone in
    identity = await _identity_now(state, identity)
    standing.presented(identity)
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
    if org_id is not None and env is not None:
        # REQ-1523: served by the rule that picked it, as HTTP serves each request; what owning it
        # confers is settled on the identity read now.
        try:
            standing.serves(await still_serves(state, org_id, env, identity))
        except EnvironmentRefused as gone:
            raise EnvironmentEnded(str(gone)) from gone
    if await role_probe.suspended(identity, org_id, transport):  # REQ-2076
        raise SignInEnded
    if roles_in is None:
        return Renewed(standing, identity, None)
    try:
        holds = await sign_in(state, identity, roles_in)
    except PermissionError as gone:
        raise SignInEnded from gone
    standing.until(holds)
    await _loaded(state, roles_in, holds.may_name)
    return Renewed(standing, identity, holds)


def _defined(state: Any, org_id: str, roles: Iterable[str]) -> list[bool]:
    """Whether each of ``roles`` is one this worker's model of ``org_id`` defines."""
    token = set_current_org(org_id)
    try:
        return [role in state.roles for role in roles]
    finally:
        reset_current_org(token)


async def _loaded(state: Any, org_id: str, roles: Iterable[str]) -> None:
    """Have this worker hold ``roles``, held in ``org_id``, as the model stored now defines them:
    one made by another process since the last load is no role that is gone. :class:`SignInEnded`
    when the model defines none; :class:`access_watch.Unconfirmed` while it is not loaded."""
    from provisa.api.model_reload import catch_up_within

    if all(_defined(state, org_id, roles)):
        return
    runtime = state.org_registry.get(org_id)
    left = request_deadline.remaining()
    wait = _LOAD_WAIT_S if left is None else min(left, _LOAD_WAIT_S)
    if runtime is None or not await catch_up_within(runtime, wait):
        raise access_watch.Unconfirmed
    if not any(_defined(state, org_id, roles)):
        raise SignInEnded


async def _identity_now(state: Any, identity: AuthIdentity) -> AuthIdentity:
    """``identity`` read again where it is held: a personal access token's row, an account of the
    deployment's own, or one an outside directory answers for again (REQ-812)."""
    from provisa.auth.models import SignInAgain
    from provisa.auth.wiring import build_auth_provider

    provider = build_auth_provider(state.auth_config, admin_pool=state.admin_db)
    if identity.credential == "pat":
        from provisa.auth.models import OwnerListsUnread
        from provisa.auth.pat import PersonalAccessTokenStore, TokenRefused

        assert identity.credential_id is not None  # a token is known by its hash
        try:
            now = await PersonalAccessTokenStore(state.admin_db).by_hash(identity.credential_id)
            return await provider.with_owner_lists(now)
        except TokenRefused as gone:
            if gone.reason == "expired":
                raise SignInExpired from gone
            raise SignInEnded from gone
        except OwnerListsUnread as unread:
            raise SignInEnded(str(unread)) from unread
        except ValueError as gone:  # its owner no longer signs in
            raise SignInEnded from gone
    directory = state.auth_config.get("directory")
    if not (provider.rereads or directory or identity.before_directory):
        return identity
    try:
        return await provider.ask_again(identity)
    except SignInAgain as outdated:
        raise SignInOutdated from outdated
    except ValueError as gone:
        # A provider raises ValueError for an account that no longer signs in, as sign-in does.
        raise SignInEnded from gone
