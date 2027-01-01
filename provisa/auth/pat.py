# Copyright (c) 2026 Kenneth Stott
# Canary: 8e788d30-2239-4eb5-8c8b-89c6973b7a99
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Personal access tokens — the one long-lived credential every protocol accepts (REQ-1263).

A PAT is a bearer secret carrying its own org and its scopes: the roles it may act as. Every
surface resolves it through
``AuthProvider.validate_credential``, so pgwire, Bolt, Flight, gRPC, MCP and HTTP all reach the
same store without any of them knowing what a PAT is. What it may act as is settled where every
sign-in's roles are read (``provisa.auth.held_assignments``): a scope its owner still holds.

The wire form is ``provisa_pat_<43 url-safe base64 chars>``. The prefix is what lets a surface
route a presented secret to this store instead of the configured identity provider, and it is
what makes a leaked token greppable in logs and repositories.

Only the SHA-256 of the secret is stored. SHA-256 rather than bcrypt on purpose: a PAT is 256
bits of machine-generated entropy, so it is not guessable and needs no work factor, and lookup
is by hash — a per-row bcrypt cost would mean scanning every token on every request.
"""

from __future__ import annotations

import datetime
import hashlib
import secrets
from dataclasses import dataclass

from sqlalchemy import delete, select, update

from provisa.auth.models import (
    NO_END,
    AuthIdentity,
    AuthProvider,
    DirectoryUnreachable,
    OwnerListsUnread,
)
from provisa.core.org_ids import is_demo_sandbox
from provisa.core.schema_admin import personal_access_tokens, user_profiles

# Requirements: REQ-1263, REQ-2106, REQ-2219

TOKEN_PREFIX = "provisa_pat_"

# Characters of the token kept in cleartext so the owner can identify a row in the UI. Short
# enough that it is not a usable fraction of the secret.
_DISPLAY_PREFIX_LEN = 8

# 32 bytes of entropy, url-safe base64 encoded.
_TOKEN_BYTES = 32


def is_personal_access_token(token: str) -> bool:
    """True when the presented secret is shaped like a PAT and belongs to this store."""
    return token.startswith(TOKEN_PREFIX)


def hash_token(token: str) -> str:
    """The stored form of a token. Never reversible; the wire secret is shown once."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def mint_token() -> tuple[str, str, str]:
    """Generate a new token. Returns ``(secret, token_hash, display_prefix)``."""
    secret = TOKEN_PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)
    return secret, hash_token(secret), secret[: len(TOKEN_PREFIX) + _DISPLAY_PREFIX_LEN]


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _as_aware(value: datetime.datetime) -> datetime.datetime:
    """Treat a naive timestamp as UTC.

    SQLite has no timezone-aware storage, so a control plane on SQLite reads back naive
    datetimes for the same column PostgreSQL returns aware. Comparing the two raises, so the
    tz is restored here rather than every call site guessing.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.timezone.utc)
    return value


class TokenNameTaken(ValueError):
    """A name one of the owner's live tokens in the org already has: a token is told apart, and
    revoked, by its name."""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"A token named {name!r} already exists")


class TokenRefused(Exception):
    """Why a presented token is refused (REQ-2106): ``reason`` is unknown, revoked, suspended or
    expired, and the message names the token by its label when it has one. ``owner`` is the
    token's row (its user, org and label) when the token is known, and None when it is not. It is
    for the audit trail only: no caller answers a request with it (REQ-1263; REQ-2106, amended
    2026-11-24). Never a ValueError, so no sign-in surface reports it in place of
    :meth:`PersonalAccessTokenStore.validate`'s."""

    def __init__(self, reason: str, message: str, owner: TokenOwner | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.owner = owner


@dataclass(frozen=True)
class TokenOwner:
    """Whose a refused token is, as its row records it (REQ-2106, amended 2026-11-24)."""

    user_id: str
    org_id: str
    token_name: str


class PersonalAccessTokenStore:  # REQ-1263
    """Issues, validates and revokes PATs against the platform control plane."""

    #: The provider that signs the tokens' owners in, set where the store is attached to one
    #: (``build_auth_provider``): :meth:`validate` then answers with the owner's entitlement lists.
    #: None in a store that only issues, lists, revokes or names tokens.
    owners: AuthProvider | None = None

    def __init__(self, admin_pool) -> None:
        self._pool = admin_pool

    async def issue(
        self,
        *,
        user_id: str,
        org_id: str,
        name: str,
        env_name: str,
        scopes: list[str],
        expires_at: datetime.datetime | None = None,
    ) -> tuple[str, dict]:
        """Mint a token into the environment ``env_name`` (REQ-1503) that may act as the roles
        ``scopes`` names. Returns ``(secret, row)``; the secret is never recoverable afterwards.
        That its issuer holds each scope is checked where the issuer is known (the router)."""
        if not name.strip():
            raise ValueError("A token name is required")
        scopes = list(dict.fromkeys(scopes))
        if not scopes or not all(isinstance(s, str) and s.strip() for s in scopes):
            raise ValueError("A token names at least one role it may act as")
        if expires_at is not None and _as_aware(expires_at) <= _utcnow():
            raise ValueError("Token expiry must be in the future")

        async with self._pool.acquire() as conn:
            held = (
                await conn.execute_core(
                    select(personal_access_tokens.c.token_hash).where(
                        personal_access_tokens.c.user_id == user_id,
                        personal_access_tokens.c.org_id == org_id,
                        personal_access_tokens.c.name == name.strip(),
                        personal_access_tokens.c.revoked_at.is_(None),
                    )
                )
            ).fetchone()
        if held is not None:
            raise TokenNameTaken(name.strip())

        secret, token_hash, prefix = mint_token()
        row = {
            "token_hash": token_hash,
            "prefix": prefix,
            "name": name.strip(),
            "user_id": user_id,
            "org_id": org_id,
            "scopes": scopes,
            "expires_at": expires_at,
            # REQ-1503: issued INTO one environment, which the token then addresses and no other.
            "env_name": env_name,
        }
        async with self._pool.acquire() as conn:
            await conn.execute_core(personal_access_tokens.insert().values(**row))
        return secret, {k: v for k, v in row.items() if k != "token_hash"}

    async def validate(self, token: str) -> AuthIdentity:  # REQ-1263
        """Resolve a presented PAT to an identity, or raise ValueError.

        Revoked and expired tokens raise the same error as an unknown one: a caller must not
        learn from the response whether a token ever existed.

        The identity carries the owner's account — user id, email and display name off
        ``user_profiles`` — not the token's own label, so an audit row or usage report written
        under a PAT names the person who acts, the same as any interactive session. The token's
        label rides in ``raw_claims["token_name"]``, which is what distinguishes *which*
        credential of theirs was used.

        REQ-2219: it carries the owner's entitlement lists as they are now, so the token reads no
        more than its owner does; where they cannot be read the token is refused by name
        (:class:`~provisa.auth.models.OwnerListsUnread`).
        """
        try:
            identity = await self.resolve(token)
        except TokenRefused:
            raise ValueError("Invalid token") from None
        if self.owners is None:
            return identity
        try:
            return await self.owners.with_owner_lists(identity)
        except DirectoryUnreachable as down:
            raise OwnerListsUnread(
                identity.raw_claims["token_name"],
                "the identity provider that holds its owner's account could not be asked; try again",
            ) from down

    async def resolve(self, token: str) -> AuthIdentity:  # REQ-1263, REQ-2106
        """:meth:`validate`'s identity, or :class:`TokenRefused` saying why the token is refused:
        unknown, revoked, suspended or expired. The reason is the audit trail's alone: the
        developer's services route (REQ-2106, amended 2026-11-24) records it and answers as
        every sign-in does through :meth:`validate`, saying only that the token is not valid."""
        return await self.by_hash(hash_token(token))

    async def by_hash(self, token_hash: str) -> AuthIdentity:  # REQ-2404
        """:meth:`resolve`'s identity for a token known by its hash: one a connection signed in
        with, whose secret it does not keep."""
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                select(
                    personal_access_tokens.c.user_id,
                    personal_access_tokens.c.org_id,
                    personal_access_tokens.c.scopes,
                    personal_access_tokens.c.expires_at,
                    personal_access_tokens.c.revoked_at,
                    personal_access_tokens.c.suspended_at,
                    personal_access_tokens.c.name,
                    personal_access_tokens.c.env_name,
                    user_profiles.c.email,
                    user_profiles.c.display_name,
                )
                .select_from(
                    personal_access_tokens.outerjoin(
                        user_profiles,
                        user_profiles.c.user_id == personal_access_tokens.c.user_id,
                    )
                )
                .where(personal_access_tokens.c.token_hash == token_hash)
            )
            fetched = result.fetchone()
            if fetched is None:
                raise TokenRefused("unknown", "the personal access token is not known here")
            row = dict(fetched._mapping)
            owner = TokenOwner(row["user_id"], row["org_id"], row["name"])
            if row["revoked_at"] is not None:
                raise TokenRefused(
                    "revoked", f"the personal access token {row['name']!r} is revoked", owner
                )
            # REQ-2076: a suspended token is refused as a revoked one is, until an admin lifts it.
            if row["suspended_at"] is not None:
                raise TokenRefused(
                    "suspended", f"the personal access token {row['name']!r} is suspended", owner
                )
            if row["expires_at"] is not None and _as_aware(row["expires_at"]) <= _utcnow():
                raise TokenRefused(
                    "expired", f"the personal access token {row['name']!r} has expired", owner
                )
            await conn.execute_core(
                update(personal_access_tokens)
                .where(personal_access_tokens.c.token_hash == token_hash)
                .values(last_used_at=_utcnow())
            )

        ends = None if row["expires_at"] is None else int(_as_aware(row["expires_at"]).timestamp())
        return AuthIdentity(
            user_id=row["user_id"],
            email=row["email"],
            display_name=row["display_name"],
            # A token carries no role claim of its own: the roles it acts as are its scopes that
            # its owner holds when it is used, read where every sign-in's roles are
            # (provisa.auth.held_assignments).
            roles=[],
            raw_claims={
                "pat": True,
                "scopes": list(row["scopes"]),
                "token_name": row["name"],
            },
            active_org_id=row["org_id"],
            # REQ-1503: the environment comes from the credential. The routing serves the request
            # from it and refuses a header that names another. The one exception (REQ-2053): a
            # demo sandbox's token addresses its whole org, which is its person's alone and thrown
            # away, so its visitor is served by whichever of its environments they switch to.
            credential_env=None if is_demo_sandbox(row["org_id"]) else row["env_name"],
            credential="pat",
            credential_id=token_hash,
            proven_until=NO_END if ends is None else ends,
            credential_ends=ends,
        )

    async def list_for_user(self, user_id: str, org_id: str) -> list[dict]:
        """Every token the user holds in this org, newest first. Never returns a secret."""
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                select(
                    personal_access_tokens.c.token_hash,
                    personal_access_tokens.c.prefix,
                    personal_access_tokens.c.name,
                    personal_access_tokens.c.scopes,
                    personal_access_tokens.c.created_at,
                    personal_access_tokens.c.expires_at,
                    personal_access_tokens.c.last_used_at,
                    personal_access_tokens.c.revoked_at,
                    personal_access_tokens.c.env_name,
                ).where(
                    personal_access_tokens.c.user_id == user_id,
                    personal_access_tokens.c.org_id == org_id,
                )
            )
            rows = [dict(r._mapping) for r in result.fetchall()]
        rows.sort(key=lambda r: _as_aware(r["created_at"]), reverse=True)
        return rows

    async def revoke(self, *, token_hash: str, user_id: str) -> bool:
        """Revoke one token. Scoped to its owner so a hash alone cannot revoke another's token.

        Returns False when the token does not exist, is not the caller's, or is already revoked.
        """
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                update(personal_access_tokens)
                .where(
                    personal_access_tokens.c.token_hash == token_hash,
                    personal_access_tokens.c.user_id == user_id,
                    personal_access_tokens.c.revoked_at.is_(None),
                )
                .values(revoked_at=_utcnow())
            )
        return result.rowcount > 0

    async def suspend(self, *, token_hash: str, reason: str) -> bool:  # REQ-2076
        """Suspend one token: it is refused until an administrator lifts it. Returns False when
        no live, unsuspended token has that hash."""
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                update(personal_access_tokens)
                .where(
                    personal_access_tokens.c.token_hash == token_hash,
                    personal_access_tokens.c.revoked_at.is_(None),
                    personal_access_tokens.c.suspended_at.is_(None),
                )
                .values(suspended_at=_utcnow(), suspended_reason=reason)
            )
        return result.rowcount > 0

    async def lift_suspension(self, *, token_hash: str, org_id: str) -> bool:  # REQ-2076
        """Lift the suspension of one of ``org_id``'s tokens. Returns False when it has none."""
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                update(personal_access_tokens)
                .where(
                    personal_access_tokens.c.token_hash == token_hash,
                    personal_access_tokens.c.org_id == org_id,
                    personal_access_tokens.c.suspended_at.is_not(None),
                )
                .values(suspended_at=None, suspended_reason=None)
            )
        return result.rowcount > 0

    async def list_suspended(self, org_id: str) -> list[dict]:  # REQ-2076
        """Every suspended, unrevoked token of ``org_id``, newest suspension first."""
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                select(
                    personal_access_tokens.c.token_hash,
                    personal_access_tokens.c.prefix,
                    personal_access_tokens.c.name,
                    personal_access_tokens.c.user_id,
                    personal_access_tokens.c.suspended_at,
                    personal_access_tokens.c.suspended_reason,
                ).where(
                    personal_access_tokens.c.org_id == org_id,
                    personal_access_tokens.c.suspended_at.is_not(None),
                    personal_access_tokens.c.revoked_at.is_(None),
                )
            )
            rows = [dict(r._mapping) for r in result.fetchall()]
        rows.sort(key=lambda r: _as_aware(r["suspended_at"]), reverse=True)
        return rows

    async def revoke_all_for_user_in_org(self, *, user_id: str, org_id: str) -> int:
        """Revoke every token a user holds in one org. Called when their membership ends —
        a departed member's long-lived credential must stop working with the membership, not
        at its own expiry."""
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                update(personal_access_tokens)
                .where(
                    personal_access_tokens.c.user_id == user_id,
                    personal_access_tokens.c.org_id == org_id,
                    personal_access_tokens.c.revoked_at.is_(None),
                )
                .values(revoked_at=_utcnow())
            )
        return result.rowcount

    async def revoke_all_for_environment(self, *, org_id: str, env_name: str) -> int:
        """Revoke every token issued into one environment of an org (REQ-1503). Called when the
        environment is retired: its keys address nothing else, so they end with it, and the keys
        of every other environment keep working."""
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                update(personal_access_tokens)
                .where(
                    personal_access_tokens.c.org_id == org_id,
                    personal_access_tokens.c.env_name == env_name,
                    personal_access_tokens.c.revoked_at.is_(None),
                )
                .values(revoked_at=_utcnow())
            )
        return result.rowcount

    async def purge_revoked_before(self, cutoff: datetime.datetime) -> int:
        """Delete revoked tombstones older than *cutoff*, so the audit window is bounded."""
        async with self._pool.acquire() as conn:
            result = await conn.execute_core(
                delete(personal_access_tokens).where(
                    personal_access_tokens.c.revoked_at.is_not(None),
                    personal_access_tokens.c.revoked_at < cutoff,
                )
            )
        return result.rowcount
