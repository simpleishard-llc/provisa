# Copyright (c) 2026 Kenneth Stott
# Canary: 152cabb2-0359-4e32-a0d0-28b5698898e0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Generic OIDC/OAuth 2.0 JWT validation provider."""

from __future__ import annotations

import time

import httpx
import jwt

from provisa.auth.models import AuthIdentity, AuthProvider
from provisa.auth.token_check import JwksTokens

# Requirements: REQ-120, REQ-123


class OAuthProvider(AuthProvider):  # REQ-120, REQ-123
    """Validates JWTs via generic OIDC discovery."""

    provider_name: str = "oauth"

    def __init__(
        self,
        discovery_url: str,
        client_id: str,
        audience: str | None = None,
        role_claim: str = "roles",
        entitlements_claim: str | None = None,
    ) -> None:
        self._discovery_url = discovery_url
        self._client_id = client_id
        self._audience = audience or client_id
        self._role_claim = role_claim
        self._entitlements_claim = entitlements_claim  # REQ-2219
        self._jwks_client: jwt.PyJWKClient | None = None
        self._jwks_fetched_at: float = 0.0
        self._jwks_ttl: float = 3600.0
        self._discovery_doc: dict | None = None
        # REQ-890: the token must come from the configured issuer, and must carry the claims the
        # check rests on — an absent claim is a refusal, not a pass.
        self._tokens = JwksTokens(
            lambda: self._get_jwks_client(),
            audience=self._audience,
            issuer=lambda: self._discovery()["issuer"],
        )

    def sign_in_settings(self) -> dict[str, str | None]:  # REQ-1263
        return {
            "issuer": self._discovery_url,
            "roles": self._role_claim,
            "lists": self._entitlements_claim,
        }

    def _discovery(self) -> dict:
        """The issuer's discovery document, fetched once."""
        if self._discovery_doc is None:
            resp = httpx.get(self._discovery_url, timeout=10)
            resp.raise_for_status()
            self._discovery_doc = resp.json()
        assert self._discovery_doc is not None
        return self._discovery_doc

    def _fetch_jwks_uri(self) -> str:
        return self._discovery()["jwks_uri"]

    def _get_jwks_client(self) -> jwt.PyJWKClient:
        now = time.monotonic()
        if self._jwks_client is None or (now - self._jwks_fetched_at) > self._jwks_ttl:
            uri = self._fetch_jwks_uri()
            self._jwks_client = jwt.PyJWKClient(uri)
            self._jwks_fetched_at = now
        return self._jwks_client

    async def validate_token(self, token: str) -> AuthIdentity:  # REQ-120, REQ-123
        decoded, proven = self._tokens.proven(token)
        roles = decoded.get(self._role_claim, [])
        if isinstance(roles, str):
            roles = [roles]
        return AuthIdentity(
            user_id=decoded["sub"],
            email=decoded.get("email"),
            # REQ-1261: the issuer's own statement; absent or false, the address matches nothing.
            email_verified=decoded.get("email_verified") is True,
            display_name=decoded.get("name"),
            roles=roles,
            raw_claims=decoded,
            entitlements_claim=self._entitlements_claim,
            proven_until=proven,
            credential_ends=int(decoded["exp"]),
        )
