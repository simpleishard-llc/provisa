# Copyright (c) 2026 Kenneth Stott
# Canary: 81c145bc-e238-4939-a509-fa64e81d2c3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Firebase ID token validation provider."""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import replace

from provisa.auth.attributes import idp_attributes
from provisa.auth.models import (
    OWNER_LISTS_CLAIM,
    AuthIdentity,
    AuthProvider,
    DirectoryUnreachable,
    SignInAgain,
    has_ended,
    lists_claim,
    readable_lists,
    said_at_sign_in,
)
from provisa.auth.owner_sign_ins import SignInKept
from provisa.auth.token_check import proven_until
from provisa.core.secrets import resolve_secrets
from provisa.entitlements.lists import flat_entries, parse_idp_entitlements

# Requirements: REQ-120, REQ-121, REQ-1263, REQ-2219, REQ-2440

log = logging.getLogger(__name__)

firebase_admin = None
credentials = None
firebase_auth = None
firebase_errors = None
google_auth_errors = None
try:
    import firebase_admin  # pyright: ignore[reportMissingImports]
    from firebase_admin import credentials, auth as firebase_auth  # pyright: ignore[reportMissingImports]
    from firebase_admin import exceptions as firebase_errors  # pyright: ignore[reportMissingImports]
    from google.auth import exceptions as google_auth_errors  # pyright: ignore[reportMissingImports]

    _HAS_FIREBASE = True
except ImportError:
    _HAS_FIREBASE = False


#: The claims an ID token carries of the sign-in: Firebase's own, which no custom claim may be
#: named (the Admin SDK's reserved claims), and the account's id.
_SIGN_IN_CLAIMS = frozenset(
    "acr amr at_hash aud auth_time azp c_hash cnf exp firebase iat iss jti nbf nonce sub "
    "uid user_id".split()
)


def _said_of_the_sign_in(token: dict) -> dict:
    """The claims of ``token`` that Firebase issued for the sign-in itself."""
    said = {name: value for name, value in token.items() if name in _SIGN_IN_CLAIMS}
    if token.get("firebase", {}).get("sign_in_provider") == "anonymous" and "provider_id" in token:
        said["provider_id"] = token["provider_id"]  # Firebase's own, in an anonymous token alone
    return said


def _profile(record, token: dict) -> dict:
    """The profile claims a token issued now for the account ``record`` carries: each it has.
    Whether an address is verified is said beside one, or where ``token`` said it without."""
    profile = {
        "name": record.display_name,
        "picture": record.photo_url,
        "phone_number": record.phone_number,
    }
    if record.email is not None or "email_verified" in token:
        profile.update(email=record.email, email_verified=record.email_verified is True)
    return {name: value for name, value in profile.items() if value is not None}


class FirebaseAuthProvider(AuthProvider):  # REQ-120, REQ-121
    """Validates Firebase ID tokens via firebase-admin SDK."""

    provider_name: str = "firebase"
    rereads = True  # REQ-812: the Admin SDK reads a user's record and custom claims

    def __init__(
        self,
        firebase_config: dict,
        entitlements_claim: str | None = None,
        mapped_claims: Collection[str] = (),
    ) -> None:
        """``mapped_claims``: the claims the deployment's role mapping rules read."""
        if not _HAS_FIREBASE:
            raise ImportError("firebase-admin is required: pip install provisa[firebase]")
        project_id = firebase_config.get("project_id")
        if not project_id:
            raise ValueError("firebase.project_id is required")
        # Resolve ${env:...} placeholders; an unset FIREBASE_SERVICE_ACCOUNT_KEY
        # yields "" (no key file) rather than a literal path that would be opened.
        service_account_key = resolve_secrets(
            firebase_config.get("service_account_key") or "", credential=True
        )
        self._project_id = project_id
        self._entitlements_claim = entitlements_claim  # REQ-2219
        self._mapped_claims = frozenset(mapped_claims)  # REQ-120
        if not firebase_admin._apps:  # type: ignore[union-attr]
            cred = (
                credentials.Certificate(service_account_key)  # type: ignore[union-attr]
                if service_account_key
                else credentials.ApplicationDefault()  # type: ignore[union-attr]
            )
            firebase_admin.initialize_app(cred, {"projectId": project_id})  # type: ignore[union-attr]

    async def validate_token(self, token: str) -> AuthIdentity:  # REQ-120, REQ-121
        # The middleware maps ValueError/PyJWTError to 401 and lets everything else propagate as
        # 500 (infra/misconfig). firebase-admin raises its own typed errors: the token-validation
        # ones (malformed/expired/revoked/disabled user) are client faults → re-raise as ValueError
        # so the caller gets 401; CertificateFetchError (JWKS fetch failure) and the rest propagate.
        try:
            decoded = firebase_auth.verify_id_token(token)  # type: ignore[union-attr]
        except (
            firebase_auth.InvalidIdTokenError,  # type: ignore[union-attr]
            firebase_auth.ExpiredIdTokenError,  # type: ignore[union-attr]
            firebase_auth.RevokedIdTokenError,  # type: ignore[union-attr]
            firebase_auth.UserDisabledError,  # type: ignore[union-attr]
        ) as e:
            raise ValueError(str(e)) from e
        return AuthIdentity(
            user_id=decoded["uid"],
            email=decoded.get("email"),
            # REQ-1261: the issuer's own statement; absent or false, the address matches nothing.
            email_verified=decoded.get("email_verified") is True,
            display_name=decoded.get("name"),
            roles=decoded.get("roles", []),
            raw_claims=decoded,
            entitlements_claim=self._entitlements_claim,
            proven_until=proven_until(decoded),
            credential_ends=proven_until(decoded),
        )

    async def reread(self, identity: AuthIdentity) -> AuthIdentity:  # REQ-812
        """The Firebase user behind ``identity``, its profile and custom claims read again through
        the Admin SDK: the ``roles`` claim an ID token carries is one of them. :class:`SignInAgain`
        when the token carries a claim Provisa reads, of the profile or a custom one, that the
        account does not have, or has with another value."""
        import asyncio

        try:
            record = await asyncio.to_thread(firebase_auth.get_user, identity.user_id)  # type: ignore[union-attr]
        except firebase_auth.UserNotFoundError as e:  # type: ignore[union-attr]
            raise ValueError(str(e)) from e
        except (firebase_errors.FirebaseError, google_auth_errors.GoogleAuthError) as e:  # type: ignore[union-attr]
            # Any other answer than the account's is no answer about it: an outage, a quota, the
            # service account's own credentials.
            raise DirectoryUnreachable(f"Firebase could not be asked: {e}") from e
        if record.disabled:
            raise ValueError(f"Firebase user {identity.user_id!r} is disabled")
        # The Admin SDK answers None for a user with no custom claims set: then it has no roles,
        # exactly as an ID token without a ``roles`` claim has none (validate_token).
        # A custom claim named like one of the profile's stands over it.
        token = identity.raw_claims if identity.token_claims is None else identity.token_claims
        held = {**_profile(record, token), **(record.custom_claims or {})}
        said = _said_of_the_sign_in(token)
        # REQ-2440: a claim changed on the account since, or taken off it, looks the same as one the
        # token alone was given (a blocking function's sessionClaims stand over the account's). What
        # a new token would say cannot be asked, and is not guessed. The profile's are no different:
        # a person sets their own name, which must not replace one their token was given.
        others = sorted(
            name
            for name, value in token.items()
            if name not in said and self._says_other(name, value, held)
        )
        if others:
            log.warning(
                "Firebase user %r must sign in again: the account does not have %s as its token "
                "carries it",
                identity.user_id,
                ", ".join(others),
            )
            raise SignInAgain("the account's claims are not those of its token")
        return AuthIdentity(
            user_id=record.uid,
            email=held.get("email"),
            email_verified=held.get("email_verified") is True,
            display_name=held.get("name"),
            roles=held.get("roles", []),
            raw_claims={**said, **held},
            entitlements_claim=self._entitlements_claim,
            token_claims=token,
        )

    def _says_other(self, name: str, value: object, held: dict) -> bool:  # REQ-2440
        """Whether a token's claim ``name`` is not the account's own of ``held``, and Provisa
        reads the one or the other: a value it reads nothing in may stand over one it does."""
        if name not in held:
            return self._is_read(name, value)
        now = held[name]
        return value != now and (self._is_read(name, value) or self._is_read(name, now))

    def _is_read(self, name: str, value: object) -> bool:
        """Whether Provisa reads the claim ``name`` for a role, a list or an attribute."""
        return (
            name in ("roles", self._entitlements_claim)
            or name in self._mapped_claims
            or bool(flat_entries(value))
            or bool(idp_attributes({name: value}))
        )

    def sign_in_settings(self) -> dict[str, str | None]:  # REQ-1263
        return {"issuer": self._project_id, "lists": self._entitlements_claim}

    def kept_of(self, identity: AuthIdentity) -> SignInKept:  # REQ-1263
        """What the ID token said: it may carry claims its account does not (a custom token's own,
        a blocking function's), and the Admin SDK answers for the account alone."""
        return said_at_sign_in(identity)

    async def owner_now(self, user_id: str) -> AuthIdentity | None:  # REQ-1263, REQ-2219
        """The Firebase user ``user_id``, asked for now, held to what their last sign-in said; None
        when they sign in first. A role is one both name. A list the account does not have is the
        sign-in's, until that sign-in ends. Of a list both have, the account's stands where it is
        within the sign-in's; else what a new token would say cannot be told, as in
        :meth:`reread`, and :class:`SignInAgain` says so."""
        account = await self.reread(
            AuthIdentity(user_id=user_id, email=None, display_name=None, roles=[])
        )
        kept = await self.last_sign_in(user_id)
        if kept is None:
            return None
        lists = parse_idp_entitlements(account.raw_claims, account.entitlements_claim)
        for role, kinds in readable_lists(kept).items():
            for kind, said in kinds.items():
                held = lists.setdefault(role, {}).get(kind)
                if held is None:
                    if has_ended(kept):
                        return None
                    lists[role][kind] = said
                elif not set(held) <= set(said):
                    raise SignInAgain(
                        "what its owner's account holds has changed since their last sign-in; "
                        "they sign in again"
                    )
        return replace(
            account,
            # A custom claim may be null, which names no role.
            roles=[role for role in account.roles or () if role in kept.roles],
            raw_claims=lists_claim(lists),
            entitlements_claim=OWNER_LISTS_CLAIM,
        )


def delete_user(uid: str) -> None:  # REQ-1931
    """Permanently delete a Firebase Auth account by uid via the Admin SDK.

    Requires an initialized firebase_admin app (``FirebaseAuthProvider.__init__``). Raises
    ``firebase_auth.UserNotFoundError`` if the uid does not exist and propagates every other
    SDK error — the caller decides how to scope and report this, never this function.
    """
    if not _HAS_FIREBASE:
        raise ImportError("firebase-admin is required: pip install provisa[firebase]")
    firebase_auth.delete_user(uid)  # type: ignore[union-attr]
