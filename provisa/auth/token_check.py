# Copyright (c) 2026 Kenneth Stott
# Canary: 45051e39-fb70-4aab-9c51-c63d9c8f405f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A JWT's signature and claims, checked by the one compiled check (rust/ops/token; REQ-2404,
docs/arch/compiled-operations.md section 2).

Python gives it each provider's rules, reads an identity provider's JWKS when it asks, and raises
PyJWT's exception with PyJWT's text for a refusal: callers catch the class and log the text. No
token is checked anywhere else; PyJWT signs, and reads the JWKS.
"""

# Requirements: REQ-2404, REQ-120, REQ-122, REQ-890

from __future__ import annotations

import itertools
import json
import logging
import threading
import time
import warnings
from collections.abc import Callable
from functools import lru_cache

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from jwt import exceptions
from jwt.algorithms import HMACAlgorithm
from jwt.utils import base64url_decode
from jwt.warnings import InsecureKeyLengthWarning

from provisa._encoders.token import Rules, Verdict

log = logging.getLogger(__name__)

# Each published snapshot's number: a higher one is a later configuration or key set.
_generations = itertools.count(1)

# The RSA key sizes the compiled check verifies with.
_RSA_BITS = range(1024, 8193)
# PyJWT's refusal of a key that is no RSA public key.
_NOT_RSA = "Could not parse the provided public key."


def session_claims(
    token: str, secret: str, *, audience: str | None = None, required: tuple[str, ...] = ()
) -> dict:
    """The claims of a token this deployment signed with ``secret`` (HS256), or PyJWT's exception."""
    return _claims(_secret_rules(secret, audience, required).check(token, int(time.time())), token)


# A deployment has one secret and a few providers; a replaced secret's rules fall out.
@lru_cache(maxsize=16)
def _secret_rules(secret: str, audience: str | None, required: tuple[str, ...]) -> Rules:
    hs256 = HMACAlgorithm(HMACAlgorithm.SHA256)
    audiences = None if audience is None else [audience]
    try:
        key = hs256.prepare_key(secret)
    except exceptions.InvalidKeyError as exc:  # a public key as a secret: every token is refused
        return Rules(
            next(_generations),
            [],
            unusable=[(None, "HS256", str(exc))],
            audience=audiences,
            required=list(required),
        )
    short = hs256.check_key_length(key)
    if short:
        warnings.warn(short, InsecureKeyLengthWarning, stacklevel=2)
    return Rules(
        next(_generations), [(None, "HS256", key)], audience=audiences, required=list(required)
    )


def proven_until(claims: dict) -> int | None:  # REQ-2404
    """``AuthIdentity.proven_until`` of a token just checked: its ``exp``, which the check has read
    as whole seconds; None for a token without one."""
    ends = claims.get("exp")
    return None if ends is None else int(ends)


class JwksTokens:  # REQ-122, REQ-890
    """One identity provider's tokens: RS256, by the keys of its JWKS.

    The keys are a snapshot, read again when their lifetime ends or a token names a ``kid`` it does
    not hold (a rotated key). ``client`` reads them, and decides how soon after one read another is
    made; ``issuer`` may itself read the provider's discovery document, so it is asked at first use.
    """

    _REQUIRED = ["exp", "iss", "aud"]

    def __init__(
        self, client: Callable[[], jwt.PyJWKClient], *, audience: str, issuer: Callable[[], str]
    ) -> None:
        self._client = client
        self._audience = audience
        self._issuer = issuer
        self._rules: Rules | None = None
        self._reading = threading.Lock()

    def claims(self, token: str) -> dict:
        """The token's claims, or PyJWT's exception. A JWKS that cannot be read raises."""
        return self._checked(token)[0]

    def proven(self, token: str) -> tuple[dict, int]:  # REQ-2404
        """As :meth:`claims`, and ``AuthIdentity.proven_until``: the token's end, or the end of the
        keys it was checked with, after which the provider may have withdrawn its key."""
        claims, rules = self._checked(token)
        assert rules.keys_valid_until is not None  # a JWKS's always has one
        return claims, min(int(claims["exp"]), rules.keys_valid_until)

    def _checked(self, token: str) -> tuple[dict, Rules]:
        now = int(time.time())
        rules = self._rules
        if rules is None:
            # No key yet: the check asks for them once it has read the token.
            rules = self._published([], [], keys_valid_until=0)
        while True:
            verdict = rules.check(token, now)
            if not verdict.keys_stale:
                return _claims(verdict, token), rules
            with self._reading:
                held = self._rules
                # Another caller may have read the keys while this one waited.
                if held is None or held is rules:
                    held = self._rules = self._read(verdict.kid, now)
                rules = held

    def _read(self, named: bytes | None, now: int) -> Rules:
        kid = None if named is None else named.decode("utf-8", "surrogatepass")
        client = self._client()
        # Raises PyJWT's refusal of a token whose kid no key has, one that names no kid included.
        found = client.get_signing_key(kid)  # pyright: ignore[reportArgumentType]
        usable: list[tuple[str | None, str, bytes]] = []
        unusable: list[tuple[str | None, str, str]] = []
        seen: set[str] = set()
        for entry in (found, *client.get_signing_keys()):
            entry_id = entry.key_id
            if not isinstance(entry_id, str) or entry_id in seen:
                continue  # no token can name it, or the first key of a kid is its key
            seen.add(entry_id)
            key = entry.key
            if isinstance(key, RSAPublicKey) and key.key_size in _RSA_BITS:
                usable.append(
                    (entry_id, "RS256", key.public_bytes(Encoding.DER, PublicFormat.PKCS1))
                )
                continue
            if isinstance(key, RSAPublicKey):
                log.warning(
                    "JWKS key %r is %d bits: its tokens are refused", entry_id, key.key_size
                )
            unusable.append((entry_id, "RS256", _NOT_RSA))
        return self._published(usable, unusable, keys_valid_until=now + _lifetime_left(client))

    def _published(self, usable: list, unusable: list, *, keys_valid_until: int) -> Rules:
        return Rules(
            next(_generations),
            usable,
            unusable=unusable,
            keys_valid_until=keys_valid_until,
            audience=[self._audience],
            issuer=self._issuer(),
            required=self._REQUIRED,
        )


def _lifetime_left(client: jwt.PyJWKClient) -> int:
    """Seconds until ``client`` reads its JWKS again; at least one, the second now passing."""
    cache = client.jwk_set_cache
    assert cache is not None and cache.jwk_set_with_timestamp is not None  # it has just read it
    ends = cache.jwk_set_with_timestamp.get_timestamp() + cache.lifespan
    return max(1, int(ends - time.monotonic()))


def _claims(verdict: Verdict, token: str) -> dict:
    payload = verdict.payload
    if payload is not None:
        try:
            return json.loads(payload)
        except RecursionError as exc:  # nested deeper than Python reads
            raise exceptions.DecodeError(f"Invalid payload string: {exc}") from exc
    assert verdict.refusal is not None  # neither valid nor undecided
    name, text = verdict.refusal
    if verdict.missing is not None:
        raise exceptions.MissingRequiredClaimError(verdict.missing)
    if verdict.not_json is not None:
        text = f"{text}: {_json_fault(token, verdict.not_json)}"
    raise getattr(exceptions, name)(text)


def _json_fault(token: str, segment: int) -> str:
    """What Python's json says is wrong with a segment the check found is not JSON."""
    signed = token.rsplit(".", 1)[0]
    try:
        json.loads(base64url_decode(signed.split(".", 1)[segment]))
    except (ValueError, RecursionError) as exc:
        return str(exc)
    return "not UTF-8"  # json also reads UTF-16 and UTF-32, which RFC 7519 does not allow
