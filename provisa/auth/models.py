# Copyright (c) 2026 Kenneth Stott
# Canary: d91ad9a1-a704-42fc-b69e-e4313e352f68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Auth identity and provider base classes."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from provisa.entitlements.lists import EntitlementClaimError, IdpLists, parse_idp_entitlements

if TYPE_CHECKING:
    from provisa.auth.directory_lookup import DirectoryLookup
    from provisa.auth.owner_sign_ins import OwnerSignIns, SignInKept

# Requirements: REQ-120, REQ-1263, REQ-2219, REQ-2440


#: What an organization's public visitor is called, before the organization's id. The colon keeps it
#: out of every account namespace (a Basic username cannot carry one).
_VISITOR_PREFIX = "public:"


def public_visitor_id(org_id: str) -> str:  # REQ-1058
    """The user id of ``org_id``'s public visitor: every request with no credential on its host."""
    return f"{_VISITOR_PREFIX}{org_id}"


def is_public_visitor_id(user_id: str) -> bool:  # REQ-1058
    """Whether ``user_id`` is a public visitor's: one identity many people share, no person's."""
    return user_id.startswith(_VISITOR_PREFIX)


@dataclass
class AuthIdentity:  # REQ-120
    """Authenticated user identity extracted from a token.

    roles: list of structured claims in 'role_id:domain_id' or plain 'role_id' format.
    A list supports enterprise IdPs that emit multiple role claims per user.
    """

    user_id: str
    email: str | None
    display_name: str | None
    roles: list[str]
    raw_claims: dict = field(default_factory=dict)
    # REQ-1261: whether the identity's provider vouches that ``email`` is this person's: an OIDC
    # or Firebase token's ``email_verified`` claim, or an address a SAML or LDAP directory
    # asserts. False for an address a person typed for themselves (the basic provider's accounts).
    # Read through :func:`verified_email`; an unverified address matches no invitation, no
    # organization's email rule and no grant waiting on an address.
    email_verified: bool = False
    # REQ-2219: the claim of ``raw_claims`` this identity's provider names, in its settings, for
    # the nested entitlement lists; None when it names none, and it then sends no nested lists.
    entitlements_claim: str | None = None
    active_org_id: str | None = None
    # REQ-1528: the rights held by OWNING the environment this request is bound to. Derived from
    # ``environments.created_by`` when the environment is bound (``env_routing``), never stored and
    # never carried by a token; empty everywhere but inside the environment the caller created.
    env_capabilities: frozenset[str] = frozenset()
    # REQ-1503: the environment a non-interactive credential addresses -- the one a personal
    # access token was issued into. None for an interactive session, which names its environment
    # on each request. Set, it is the environment the request is served by, and a request naming
    # another is refused.
    credential_env: str | None = None
    # The claims of the roles this request acts as -- the roles it NAMES (X-Provisa-Role), each
    # held, or the default role when it names none. Rights are read from these, never from every
    # role the identity holds (``roles``): a user exercises a right only acting as a role that
    # carries it. Bound by the auth middleware for each request; None until then.
    acting_roles: list[str] | None = None
    # REQ-1528 (amended 2026-11-14): whether ``acting_roles`` are every role the identity holds
    # that reads data. Acting as fewer, the request has exactly the picked roles' rights, and
    # nothing for owning its environment (``owner_rights``). Settled with ``acting_roles``; None
    # until then.
    acts_as_all: bool | None = None
    # REQ-1528: the role ``acts_as_all`` was settled for, as the sign-in resolved what the request
    # named. Work run as another role the caller holds settles its own. None until then.
    acts_as: str | None = field(default=None, compare=False)
    # REQ-1382: the attributes the org records for this user (provisa.auth.attributes), read from
    # the org the request is bound to. They overlay the provider's claims as session variables.
    # Bound by the auth middleware with the acting roles; None until then.
    org_attributes: dict[str, str] | None = None
    # REQ-2057: derived role id -> its parent ('' for a parent), the roles the identity holds for
    # what its attributes say about a declared attribute. Bound with the attributes.
    derived_roles: dict[str, str] | None = None
    # REQ-2076: the kind of credential the request presented -- "pat" (a personal access token),
    # "idp" (a token an external identity provider signed), or None (a session or password this
    # deployment checks itself) -- and, for a PAT, its id (the token's hash). Set where the
    # credential is validated (AuthProvider.validate_credential).
    credential: str | None = None
    credential_id: str | None = None
    # REQ-2404: the second (Unix time) until which the credential stays proven by what was read of
    # it, so that only a write the control plane's ``access`` stamp records can end it sooner. None
    # when each request must ask again (a directory is read every time, an unknown end): the
    # identity is then never kept for the compiled request path.
    proven_until: int | None = None
    # REQ-2404: the second (Unix time) the presented credential itself ends, as its issuer wrote it:
    # a token's ``exp``, a personal access token's expiry. None for a password and for a token
    # without one. Not ``proven_until``, which may be sooner (the signing keys' own lifetime) and is
    # None where each request asks a directory again. An open pgwire or Bolt connection ends at it
    # (provisa.auth.standing).
    credential_ends: int | None = None
    # REQ-2440: this identity as its token alone gives it, where a directory's groups were joined to
    # its claims; None where none was asked. What a later answer is joined to, so a group taken
    # away in the directory is gone from it.
    before_directory: AuthIdentity | None = field(default=None, repr=False)
    # REQ-2404: ``time.monotonic()`` when the directory was asked for the groups joined. An open
    # connection counts its 5 seconds from here, not from its sign-in (provisa.auth.standing).
    directory_asked_at: float | None = field(default=None, compare=False, repr=False)
    # REQ-2440: the claims of the token signed in with, set once the account has been read again
    # (AuthProvider.reread) and ``raw_claims`` are the account's; None while they are the token's.
    token_claims: dict | None = field(default=None, compare=False, repr=False)
    # REQ-1263: the role claims a personal access token's owner holds by their identity provider,
    # in the form of ``roles``. Set where the token is validated (AuthProvider.with_owner_lists);
    # None for any other credential, and for a token its owner's provider was not asked about.
    owner_roles: list[str] | None = field(default=None, repr=False)

    @property
    def owner_rights(self) -> frozenset[str]:  # REQ-1528
        """What owning the environment served adds to the rights of the roles acted as: all it
        confers when the identity acts as every role it holds, nothing when it acts as fewer. What
        every rights check reads; ``env_capabilities`` is the grant itself."""
        if not self.env_capabilities:
            return frozenset()
        if self.acts_as_all is None:
            raise RuntimeError(
                f"identity {self.user_id!r} owns the environment it is served, and nothing settled "
                "whether it acts as every role it holds: that is settled with its acting roles"
            )
        return self.env_capabilities if self.acts_as_all else frozenset()


#: The claim a directory's groups are read as: the one the LDAP sign-in gives its own.
GROUPS_CLAIM = "groups"

#: REQ-2440: where a directory's groups stand when the token's own groups claim is not a list: that
#: claim stays what the token said. Only the lookup writes it; a token's claim of this name is
#: dropped, and it is read as groups only of an identity a directory was asked for.
DIRECTORY_GROUPS_CLAIM = "provisa_directory_groups"

#: REQ-2404: ``proven_until`` of a credential with no end of its own.
NO_END = 2**62


def verified_email(identity: AuthIdentity | None) -> str | None:  # REQ-1261
    """The address ``identity`` may be matched by -- an invitation sent to it, an organization's
    email rule, a grant waiting on it: its email when its provider verified it, else None."""
    if identity is None or not identity.email_verified:
        return None
    return identity.email


@dataclass
class RoleAssignment:  # REQ-120
    """A resolved (role_id, domain_id) pair for a user.

    domain_id == '*' means the role applies across all domains.
    """

    role_id: str
    domain_id: str
    # REQ-2077: when the grant ends; None for one that does not. No part of which grant it is.
    expires_at: datetime | None = field(default=None, compare=False)


class SignInAgain(ValueError):  # REQ-2440
    """The credential signed in with says of the account what the account does not hold: only a new
    sign-in says what the person holds now."""


class DirectoryUnreachable(Exception):  # REQ-812
    """An outside directory could not be asked what it holds of an account: unknown, which is
    not a refusal."""


class OwnerListsUnread(PermissionError):  # REQ-1263, REQ-2219
    """A personal access token whose owner's entitlement lists and roles cannot be read now. It is
    refused and says so: without them it would read the whole role. Never a ValueError: the token is a
    known one, and no attempt at guessing one is counted."""

    def __init__(self, token_name: str, why: str) -> None:
        super().__init__(f"The personal access token {token_name!r} is refused: {why}")


#: The claim of a personal access token's identity its owner's lists are bound from. No credential
#: carries it: it is set where the token is validated (:meth:`AuthProvider.with_owner_lists`).
OWNER_LISTS_CLAIM = "owner_entitlements"


#: What a caller refused for a :class:`DirectoryUnreachable` is told, on every transport. The
#: exception's own text names the deployment's directory and is for the operator's log.
DIRECTORY_NOT_ASKED = (
    "the directory that says what this account holds could not be asked; try again"
)


class AuthProvider(ABC):  # REQ-120
    """Abstract base for authentication providers."""

    # Stable provider identifier (e.g. "firebase", "basic"), set by each concrete
    # provider. Recorded on user_profiles; a missing one is a wiring bug.
    provider_name: str

    # REQ-1263: the personal-access-token store, attached by ``build_auth_provider`` when the
    # platform control plane is available. None on a deployment without one, in which case a
    # PAT-shaped credential is simply not a PAT and goes to the provider like any other token.
    pat_store: Any = None

    # REQ-1263: the sign-ins kept for personal access tokens (provisa.auth.owner_sign_ins), attached
    # with the token store.
    sign_ins: OwnerSignIns | None = None

    # REQ-1263: whether a person's roles are their sign-in's own (``auth.assignments_source:
    # claims``), so that a token of theirs rests on the sign-in for them. Set with the token store.
    supplies_roles: bool = True

    # REQ-125: the ``auth.superuser`` block, whose account no provider holds. Set with the token
    # store.
    superuser: dict | None = None

    # REQ-2440: the directory asked for the groups of each validated token's subject
    # (provisa.auth.directory_lookup), attached by ``build_auth_provider`` when ``auth.directory``
    # is configured. A personal access token names no subject of the identity provider's.
    directory: DirectoryLookup | None = None

    # REQ-812: whether this provider can say what a signed-in identity holds NOW, without the person
    # signing in again (:meth:`reread`). One that cannot -- an external identity provider's signed
    # token, a SAML assertion -- is trusted only until the sign-in's token expires.
    rereads: bool = False

    @property
    def auth_scheme(self) -> str:
        return "bearer"

    async def reread(self, identity: AuthIdentity) -> AuthIdentity:  # REQ-812
        """``identity`` as the provider holds it now: its roles read again at the source. Raises
        ValueError, as sign-in does, when the account no longer signs in, :class:`SignInAgain`
        when what it holds cannot be told without a new sign-in, and :class:`DirectoryUnreachable`
        when the source cannot be asked. Only a provider whose :attr:`rereads` is true answers."""
        raise NotImplementedError(
            f"auth provider {self.provider_name!r} cannot re-read a signed-in identity"
        )

    async def owner_now(self, user_id: str) -> AuthIdentity | None:  # REQ-1263, REQ-2219
        """The account ``user_id`` as far as its own sign-in would show it now, for a personal
        access token of theirs: its roles and its lists; None when that is not known until they
        sign in again. Its ``proven_until`` is how long that holds, as for a credential. Raises as
        :meth:`reread`.

        Here, for a provider that cannot be asked: what the owner's last sign-in said, until that
        sign-in ends. One that carried no list, where Provisa holds the roles, supplied nothing a
        token of theirs reads by, so its end takes nothing from the token."""
        kept = await self.last_sign_in(user_id)
        if kept is None:
            return None
        # Without the time it was issued, a kept sign-in may not be the last one: a later one that
        # carried lists may have ended first.
        supplied = self.supplies_roles or kept.lists != {} or kept.issued is None
        if supplied and has_ended(kept):
            return None
        return AuthIdentity(
            user_id=user_id,
            email=None,
            display_name=None,
            roles=list(kept.roles),
            raw_claims=lists_claim(readable_lists(kept)),
            entitlements_claim=OWNER_LISTS_CLAIM,
            # A later sign-in that says anything else moves the access stamp (REQ-2404).
            proven_until=kept.ends if supplied else NO_END,
        )

    def sign_in_settings(self) -> dict[str, str | None]:  # REQ-1263
        """The settings that say who signs people in and which claims are read of a sign-in. One
        kept under others may say something else read under these, so it is no answer."""
        return {}

    async def last_sign_in(self, user_id: str) -> SignInKept | None:  # REQ-1263
        """What is kept of ``user_id``'s last sign-in; None when they sign in first."""
        assert self.sign_ins is not None  # attached with the token store that knew the token
        return await self.sign_ins.of(self.provider_name, user_id, self.sign_in_settings())

    async def with_owner_lists(self, token: AuthIdentity) -> AuthIdentity:  # REQ-1263, REQ-2219
        """``token``, a personal access token's identity, carrying its owner's entitlement lists and
        the roles their identity provider gives them, as they are now, so it reads no more than its
        owner does. :class:`OwnerListsUnread` when they cannot be read,
        :class:`DirectoryUnreachable` when the provider cannot be asked, ValueError when the owner
        no longer signs in."""
        from provisa.api.demo_sandbox import visitor_user_id

        assert token.active_org_id is not None  # a token is issued for one org
        if token.user_id == visitor_user_id(token.active_org_id):
            # A sandbox's visitor signs in with this token alone: no provider holds an account of
            # theirs, so none sends lists or roles for it.
            token.owner_roles = []
            return token
        name = token.raw_claims["token_name"]
        try:
            owner = await self.owner_now(token.user_id)
            if owner is None:
                raise SignInAgain(
                    "no sign-in of its owner's in force says what they may read; they sign in again"
                )
            if self.directory is not None:
                # REQ-2440: the groups a directory holds for the owner are among their claims.
                owner = await self.directory.applied(owner)
            lists = parse_idp_entitlements(owner.raw_claims, owner.entitlements_claim)
        except EntitlementClaimError as unread:
            raise OwnerListsUnread(
                name, "the entitlement lists its owner's identity provider sends cannot be read"
            ) from unread
        except ValueError as unknown:
            if self._is_the_deployments_own(token.user_id):
                raise OwnerListsUnread(
                    name,
                    "its owner is this deployment's superuser, whose account no sign-in provider "
                    "holds; a token is issued by a person who signs in with the provider",
                ) from unknown
            if isinstance(unknown, SignInAgain):
                raise OwnerListsUnread(name, str(unknown)) from unknown
            raise
        assert token.proven_until is not None  # a token's row says when it ends
        return replace(
            token,
            raw_claims={**token.raw_claims, **lists_claim(lists)},
            entitlements_claim=OWNER_LISTS_CLAIM,
            owner_roles=owner.roles,
            directory_asked_at=owner.directory_asked_at,
            # None: the owner's provider is asked at each use, so the token is resolved each time.
            proven_until=None
            if owner.proven_until is None
            else min(token.proven_until, owner.proven_until),
        )

    def _is_the_deployments_own(self, user_id: str) -> bool:  # REQ-125, REQ-2290
        """Whether ``user_id`` is an account of the deployment's own that no provider holds: the
        configured superuser, or the seeded break-glass account."""
        from provisa.auth.superuser import BREAKGLASS_USERNAME, resolve_superuser_config

        configured = resolve_superuser_config(self.superuser)
        return user_id == BREAKGLASS_USERNAME or (
            configured is not None and user_id == configured["username"]
        )

    async def _signed_in(self, identity: AuthIdentity) -> AuthIdentity:  # REQ-1263
        """``identity``, just signed in, once what :meth:`owner_now` needs of it is kept."""
        kept = self.kept_of(identity)
        if kept is not None and self.sign_ins is not None:
            await self.sign_ins.keep(
                self.provider_name, identity.user_id, kept, self.sign_in_settings()
            )
        return identity

    def kept_of(self, identity: AuthIdentity) -> SignInKept | None:  # REQ-1263
        """What of a sign-in :meth:`owner_now` needs later; None where the provider answers for an
        account by its id alone."""
        return None if self.rereads else said_at_sign_in(identity)

    async def ask_again(self, identity: AuthIdentity) -> AuthIdentity:  # REQ-812, REQ-2440
        """``identity`` as the provider, where it :attr:`rereads`, and the configured directory
        hold it now: what a new sign-in would be given, no more and no less. Raises as
        :meth:`reread` does."""
        now = identity.before_directory or identity
        if self.rereads:
            # The account is read again, not the credential: what the credential decided (its kind,
            # its end, the org and environment it names) stands as it was checked.
            now = replace(
                await self.reread(now),
                credential=identity.credential,
                credential_id=identity.credential_id,
                credential_ends=identity.credential_ends,
                active_org_id=identity.active_org_id,
                credential_env=identity.credential_env,
            )
        # The directory is asked of an identity provider's subject, as at sign-in: the break-glass
        # account is no one's entry in it. Which of them this is, the credential signed in with
        # says; an account read again says nothing of it.
        if self.directory is None or identity.credential != "idp":
            return now
        return await self.directory.applied(now, ask_again=True)

    @abstractmethod
    async def validate_token(self, token: str) -> AuthIdentity:  # REQ-486
        """Validate a bearer token and return the identity."""
        ...

    async def validate_credential(self, token: str) -> AuthIdentity:  # REQ-1263
        """Resolve any bearer credential — a personal access token or a provider token.

        Every surface calls this rather than ``validate_token`` so a PAT works everywhere
        without each protocol learning what a PAT is. The token's own prefix decides which
        path runs, so this is a dispatch on credential type, never a try-one-then-the-other
        chain that would turn a rejected credential into a second guess.
        """
        return await self._with_pat(token, self.validate_token)

    async def _with_pat(self, token: str, fallback) -> AuthIdentity:
        from provisa.auth.pat import is_personal_access_token

        if self.pat_store is not None and is_personal_access_token(token):
            return await self.pat_store.validate(token)
        identity = await fallback(token)
        from provisa.security.role_probe import IDP_SIGNED

        if self.provider_name in IDP_SIGNED:
            identity.credential = "idp"  # REQ-2076
        # What is kept of the sign-in is what its token says alone: the directory is asked again.
        await self._signed_in(identity)
        return identity if self.directory is None else await self.directory.applied(identity)

    @property
    def token_validators(self) -> dict:
        """Credential presentation → the validator that accepts it.

        Read by AuthMiddleware and by every non-HTTP surface. One scheme by default; a
        provider accepting more than one presentation overrides this (REQ-124).
        """
        return {self.auth_scheme: self.validate_credential}


def lists_claim(lists: IdpLists) -> dict:
    """``lists`` as the claim :data:`OWNER_LISTS_CLAIM`, in the nested form a token sends."""
    return {
        OWNER_LISTS_CLAIM: {
            role: {kind: list(ids) for kind, ids in kinds.items()} for role, kinds in lists.items()
        }
    }


def said_at_sign_in(identity: AuthIdentity) -> SignInKept:  # REQ-1263
    """The role claims and the lists ``identity``'s sign-in carried, and how long it holds."""
    from provisa.auth.owner_sign_ins import SignInKept

    try:
        lists = parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)
    except EntitlementClaimError:
        lists = None  # a token of theirs is refused for it, as they are
    issued = identity.raw_claims.get("iat")
    return SignInKept(
        login_name=None,
        # An issuer may send the claim as null, which names no role.
        roles=() if identity.roles is None else tuple(identity.roles),
        lists=lists,
        issued=None if issued is None else int(issued),
        ends=identity.credential_ends,
    )


def readable_lists(kept: SignInKept) -> IdpLists:  # REQ-2219
    """The lists ``kept`` carried; :class:`EntitlementClaimError` when they could not be read."""
    if kept.lists is None:
        raise EntitlementClaimError("the last sign-in's entitlement lists could not be read")
    return kept.lists


def has_ended(kept: SignInKept) -> bool:  # REQ-1263
    """Whether the sign-in no longer signs its person in; one that says no end counts as ended."""
    return kept.ends is None or time.time() >= kept.ends


#: Credential presentation (a ``token_validators`` key, lower case) -> its spelling in the IANA
#: HTTP Authentication Scheme Registry, which a WWW-Authenticate challenge names (RFC 9110 §11.6.1).
#: A provider offering a scheme missing here is a defect: the KeyError names it.
REGISTERED_SCHEME: dict[str, str] = {"basic": "Basic", "bearer": "Bearer"}


def validator_for_scheme(provider: AuthProvider, scheme: str):
    """The provider's validator for one credential presentation, or None if it accepts no such.

    A surface that can only carry one presentation — MCP and Flight carry a bearer token, and
    nothing else — asks for that scheme by name instead of calling ``validate_token`` directly.
    Calling ``validate_token`` would hand a bearer token to whatever the provider's *primary*
    validator is, which for the basic provider is base64 ``user:password``: every bearer
    credential, including a PAT, fails there.
    """
    validators = getattr(provider, "token_validators", None) or {
        getattr(provider, "auth_scheme", "bearer"): provider.validate_token
    }
    return validators.get(scheme.lower())
