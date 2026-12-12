# Copyright (c) 2026 Kenneth Stott
# Canary: 9731024d-dda7-4724-827e-84cbf14a92f9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An identity provider whose JWKS answers without a network: its keys, its tokens, and the count
of the times its JWKS was read. PyJWT's client, its caching and the token check run for real."""

from __future__ import annotations

import io
import json
import time
from functools import lru_cache

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import jwks_client
from jwt.algorithms import RSAAlgorithm


@lru_cache(maxsize=None)
def rsa_key(name: str = "first", bits: int = 2048) -> rsa.RSAPrivateKey:
    """The test run's RSA key of that name."""
    return rsa.generate_private_key(public_exponent=65537, key_size=bits)


def jwk(key: rsa.RSAPrivateKey, kid: str, **members) -> dict:
    return {**RSAAlgorithm.to_jwk(key.public_key(), as_dict=True), "kid": kid, **members}


class IdentityProvider:
    """``monkeypatch`` puts it where PyJWT reads a JWKS from, whatever the URL."""

    def __init__(self, monkeypatch, *, issuer: str, audience: str) -> None:
        self.issuer = issuer
        self.audience = audience
        self.key, self.kid = rsa_key(), "k1"
        self.keys: list[dict] = [jwk(self.key, self.kid)]
        self.reads = 0
        monkeypatch.setattr(jwks_client.urllib.request, "build_opener", lambda *_: self)

    def open(self, _request, timeout=None):
        self.reads += 1
        return io.BytesIO(json.dumps({"keys": self.keys}).encode())

    def rotate(self, name: str, kid: str) -> None:
        """Sign with a new key, and publish it alone."""
        self.key, self.kid = rsa_key(name), kid
        self.keys = [jwk(self.key, kid)]

    def token(self, claims: dict, **headers) -> str:
        """A token of ``claims``, with what every accepted token holds unless they say otherwise;
        a claim of None is left out."""
        held = {
            "sub": "u1",
            "iss": self.issuer,
            "aud": self.audience,
            "exp": int(time.time()) + 300,
            **claims,
        }
        held = {name: value for name, value in held.items() if value is not None}
        return jwt.encode(held, self.key, algorithm="RS256", headers={"kid": self.kid, **headers})
