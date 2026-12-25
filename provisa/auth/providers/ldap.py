# Copyright (c) 2026 Kenneth Stott
# Canary: d6321f2b-6b16-406a-ab30-d86cd1425e6b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""LDAP directory auth provider (REQ-1265).

A user signs in with the directory's own username and password. The sequence is the standard
search-then-bind:

1. Bind as the configured service account.
2. Search ``user_base_dn`` with ``user_filter`` for the one entry the username names.
3. Bind as that entry with the presented password. The directory, not Provisa, checks it.
4. Search ``group_base_dn`` with ``group_filter`` for the groups the entry belongs to. Their
   names are the identity's roles, and ``groups`` in its claims for the role-mapping rules.

Two credential presentations, as for the local-accounts provider:

* ``Authorization: Basic`` -- API clients, pgwire and Bolt, which carry a username and password.
* ``Authorization: Bearer <session token>`` -- the browser, after ``POST /auth/login``. The
  account and its groups are re-read from the directory when the token comes back, so a user
  removed from the directory, disabled in it, or removed from a group, loses that access before
  the token expires. No password is at hand then, so the entry itself says whether it is disabled.

A refused password, an unknown user and an empty password are all ``ValueError`` (a 401). A
directory that cannot be reached, a service account that cannot bind and a filter that matches
more than one entry are operator faults and propagate.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from ldap3 import Connection
from ldap3.core.exceptions import LDAPException

from provisa.auth.ldap_directory import (
    LdapDirectory,
    LdapEntry,
    LdapSearchSettings,
    LdapUnreachable,
    let_go,
    first_value,
    within_budget,
)
from provisa.auth.models import AuthIdentity, AuthProvider, DirectoryUnreachable
from provisa.auth.owner_sign_ins import SignInKept
from provisa.auth.session_token import SessionTokens
from provisa.auth.token_check import proven_until

# Requirements: REQ-1265, REQ-2440


def _is_true(value: bytes) -> bool:
    return value.lower() == b"true"


#: What says on its own entry that an administrator disabled an account, by the attribute each
#: directory keeps it in. A lock-out after wrong passwords is none: anyone can cause one.
_DISABLED: Mapping[str, Callable[[bytes], bool]] = {
    "userAccountControl": lambda flags: bool(int(flags) & 0x2),  # Active Directory
    "msDS-UserAccountDisabled": _is_true,  # Active Directory Lightweight Directory Services
    "nsAccountLock": _is_true,  # 389 Directory Server, FreeIPA
    "pwdAccountLockedTime": lambda at: at == b"000001010000Z",  # OpenLDAP: locked for good
    "loginDisabled": _is_true,  # eDirectory
}

#: The attribute every Active Directory account has, and one its administrator may keep from the
#: service account.
_AD_NAME, _AD_FLAGS = "sAMAccountName", "userAccountControl"


@dataclass(frozen=True, kw_only=True)
class LdapSettings(LdapSearchSettings):  # REQ-1265
    """The ``auth.ldap`` block: where the directory is (:class:`LdapSearchSettings`), and what is
    read of the person who signs in.

    user_id_attribute: the attribute whose value is the stable user id, e.g. ``uid`` or
        ``entryUUID``.
    email_attribute / display_name_attribute: read when set; the identity carries no email or
        display name otherwise.
    """

    block = "auth.ldap"

    user_id_attribute: str
    email_attribute: str | None = None
    display_name_attribute: str | None = None


class LdapAuthProvider(LdapDirectory, AuthProvider):  # REQ-1265
    """Authenticates a username and password against an LDAP directory."""

    provider_name: str = "ldap"
    rereads = True  # REQ-812: the directory is searched again for the entry and its groups

    def __init__(self, settings: LdapSettings, session_secret: str | None = None) -> None:
        super().__init__(settings)
        self._settings: LdapSettings = settings
        self._sessions = SessionTokens(session_secret, audience=self.provider_name)

    @property
    def auth_scheme(self) -> str:
        return "basic"

    @property
    def token_validators(self):
        """Credential presentation -> the validator that accepts it. Read by AuthMiddleware."""
        return {"basic": self.validate_token, "bearer": self.validate_bearer}

    async def validate_bearer(self, token: str) -> AuthIdentity:  # REQ-1263
        """A bearer credential: a personal access token, else this provider's session token."""
        return await self._with_pat(token, self.validate_session_token)

    # -- directory access (blocking; called through asyncio.to_thread) ------------------------

    def _user_attributes(self) -> list[str]:
        s = self._settings
        return [a for a in (s.user_id_attribute, s.email_attribute, s.display_name_attribute) if a]

    def _signing_in(self, service: Connection, username: str, *also: str) -> LdapEntry:
        """The entry of ``username``, with the attributes ``also`` beside the identity's."""
        user = self._find_user(service, username, [*self._user_attributes(), *also])
        if user is None:
            raise ValueError("Invalid credentials")
        return user

    def _enabled(self, service: Connection, username: str) -> LdapEntry:  # REQ-2440
        """The entry of ``username``, whom no bind proves now: refused, as a bind is, when it says
        its account is disabled."""
        # A directory's own schema names what it knows; ldap3 refuses to ask for anything else.
        schema = service.server.schema
        asked = [
            name
            for name in (*_DISABLED, _AD_NAME)
            if schema is None or name in schema.attribute_types
        ]
        user = self._signing_in(service, username, *asked)
        held = {name: user.raw_attributes.get(name) or [] for name in (*_DISABLED, _AD_NAME)}
        if held[_AD_NAME] and not held[_AD_FLAGS]:
            raise LdapUnreachable(
                f"the directory gives the service account no {_AD_FLAGS} of {user.dn!r}, which "
                "says whether the account is disabled: let auth.ldap.bind_dn read it"
            )
        if any(says(value) for name, says in _DISABLED.items() for value in held[name]):
            raise ValueError("Invalid credentials")
        return user

    def _identity(self, user: LdapEntry, username: str, groups: list[str]) -> AuthIdentity:
        s = self._settings
        user_id = first_value(user.attributes.get(s.user_id_attribute))
        if not user_id:
            raise RuntimeError(
                f"LDAP entry {user.dn!r} has no {s.user_id_attribute!r} attribute "
                "(auth.ldap.user_id_attribute)"
            )
        email = first_value(user.attributes.get(s.email_attribute)) if s.email_attribute else None
        display_name = (
            first_value(user.attributes.get(s.display_name_attribute))
            if s.display_name_attribute
            else None
        )
        return AuthIdentity(
            user_id=user_id,
            email=email,
            # REQ-1261: the address is the directory's attribute, not the person's own entry.
            email_verified=bool(email),
            display_name=display_name,
            roles=groups,
            raw_claims={"username": username, "dn": user.dn, "email": email, "groups": groups},
        )

    def _authenticate_blocking(self, username: str, password: str) -> AuthIdentity:
        return within_budget(lambda: self._authenticated(username, password))

    def _authenticated(self, username: str, password: str) -> AuthIdentity:
        # RFC 4513 5.1.2: a bind with a DN and an empty password is an "unauthenticated bind",
        # which a directory may accept. It proves nothing about the user, so it never reaches one.
        if not username or not password:
            raise ValueError("Invalid credentials")
        service = self._service_connection()
        try:
            user = self._signing_in(service, username)
            as_user = self._connect(user.dn, password)
            try:
                if not as_user.bound:
                    raise ValueError("Invalid credentials")
            finally:
                let_go(as_user)
            return self._identity(user, username, self._groups(service, user, username))
        finally:
            let_go(service)

    def _lookup_blocking(self, username: str) -> AuthIdentity:
        return within_budget(lambda: self._looked_up(username))

    def _looked_up(self, username: str) -> AuthIdentity:
        service = self._service_connection()
        try:
            user = self._enabled(service, username)
            return self._identity(user, username, self._groups(service, user, username))
        finally:
            let_go(service)

    # -- the provider interface ---------------------------------------------------------------

    async def authenticate(self, username: str, password: str) -> AuthIdentity:
        return await asyncio.to_thread(self._authenticate_blocking, username, password)

    async def issue_session_token(self, username: str, password: str) -> str:
        """Verify a password against the directory and mint the browser's session token."""
        identity = await self.authenticate(username, password)
        return self._sessions.issue({"sub": identity.user_id, "username": username})

    async def password_login(self, username: str, password: str) -> str:
        """The ``POST /auth/login`` exchange (provisa/auth/login_router.py)."""
        return await self.issue_session_token(username, password)

    async def validate_session_token(self, token: str) -> AuthIdentity:
        """Validate a session token minted by ``issue_session_token``.

        The entry and its groups are re-read rather than trusted from the token: a user removed
        from the directory or from a group loses that access at once.
        """
        claims = self._sessions.verify(token)
        identity = await asyncio.to_thread(self._lookup_blocking, claims["username"])
        if identity.user_id != claims["sub"]:
            # The login name now resolves to a different account than the one that signed in.
            raise ValueError("Invalid credentials")
        # Its end alone: the directory is asked on each request, so nothing is proven until then.
        identity.credential_ends = proven_until(claims)
        return identity

    async def reread(self, identity: AuthIdentity) -> AuthIdentity:  # REQ-812
        """The directory entry behind ``identity`` and its groups, read again."""
        try:
            now = await asyncio.to_thread(self._lookup_blocking, identity.raw_claims["username"])
        except LDAPException as down:
            raise DirectoryUnreachable(f"the LDAP directory could not be reached: {down}") from down
        if now.user_id != identity.user_id:
            raise ValueError("Invalid credentials")  # the login name is another account now
        return now

    def kept_of(self, identity: AuthIdentity) -> SignInKept:  # REQ-1263
        """The login name: the directory is searched by it, and a user id does not say it."""
        return SignInKept(identity.raw_claims["username"], None, None, None)

    async def owner_now(self, user_id: str) -> AuthIdentity | None:  # REQ-1263
        """The directory entry of ``user_id``, asked for now by the name they last signed in by;
        None when they have not signed in since those are kept."""
        assert self.sign_ins is not None  # attached with the token store that knew the token
        kept = await self.sign_ins.of(self.provider_name, user_id)
        if kept is None:
            return None
        return await self.reread(
            AuthIdentity(
                user_id=user_id,
                email=None,
                display_name=None,
                roles=[],
                raw_claims={"username": kept.login_name},
            )
        )

    async def validate_token(self, token: str) -> AuthIdentity:
        """Validate an ``Authorization: Basic`` credential -- b64(username:password)."""
        try:
            decoded = base64.b64decode(token).decode("utf-8")
            username, password = decoded.split(":", 1)
        except (ValueError, binascii.Error, UnicodeDecodeError):
            raise ValueError("Invalid credentials")
        return await self._signed_in(await self.authenticate(username, password))
