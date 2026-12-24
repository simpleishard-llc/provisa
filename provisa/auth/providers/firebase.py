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

from provisa.auth.models import AuthIdentity, AuthProvider, DirectoryUnreachable
from provisa.auth.token_check import proven_until
from provisa.core.secrets import resolve_secrets

# Requirements: REQ-120, REQ-121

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


#: The claims an ID token carries of Firebase's own: those no custom claim may be named (the Admin
#: SDK's reserved claims), and the account's profile. Every other one is a custom claim.
_ISSUED_CLAIMS = frozenset(
    "acr amr at_hash aud auth_time azp c_hash cnf exp firebase iat iss jti nbf nonce sub "
    "uid user_id email email_verified name picture phone_number".split()
)


class FirebaseAuthProvider(AuthProvider):  # REQ-120, REQ-121
    """Validates Firebase ID tokens via firebase-admin SDK."""

    provider_name: str = "firebase"
    rereads = True  # REQ-812: the Admin SDK reads a user's record and custom claims

    def __init__(self, firebase_config: dict, entitlements_claim: str | None = None) -> None:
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
        """The Firebase user behind ``identity``, its custom claims read again through the Admin
        SDK: the ``roles`` claim an ID token carries is one of them."""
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
        claims = record.custom_claims or {}
        # A custom claim taken off the account since the token was issued is held no more. An
        # entitlement list only the token carries is kept by ask_again (REQ-2440).
        issued = {k: v for k, v in identity.raw_claims.items() if k in _ISSUED_CLAIMS}
        return AuthIdentity(
            user_id=record.uid,
            email=record.email,
            email_verified=record.email_verified is True,
            display_name=record.display_name,
            roles=claims.get("roles", []),
            raw_claims={**issued, **claims},
            entitlements_claim=self._entitlements_claim,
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
