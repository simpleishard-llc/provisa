# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.token (rust/ops/token), the token check.

from typing import final

@final
class Rules:
    """How one provider's tokens are checked. ``keys`` holds ``(kid, algorithm, material)`` each:
    an HS256 secret's bytes, or an RS256 public key as DER RSAPublicKey (PKCS #1). ``unusable``
    holds ``(kid, algorithm, text)`` for each key whose tokens are all refused with ``text``.

    Without ``keys_valid_until`` the rules are a deployment's one HS256 secret. With it they are a
    JWKS's RS256 keys, each with its kid, until that instant; a JWKS not read yet is no key, valid
    until 0. ValueError for anything else."""

    def __new__(
        cls,
        generation: int,
        keys: list[tuple[str | None, str, bytes]],
        *,
        unusable: list[tuple[str | None, str, str]] = ...,
        keys_valid_until: int | None = None,
        audience: list[str] | None = None,
        issuer: str | None = None,
        required: list[str] = ...,
        leeway_s: int = 0,
    ) -> Rules: ...
    @property
    def generation(self) -> int: ...
    def check(self, token: str, now: int) -> Verdict:
        """The token's verdict at ``now``, in seconds since the epoch."""

@final
class Verdict:
    """The result of one check: a ``payload``, a ``refusal``, or ``keys_stale``."""

    @property
    def payload(self) -> bytes | None:
        """A valid token's payload, JSON text."""
    @property
    def refusal(self) -> tuple[str, str] | None:
        """The PyJWT exception's name and its text."""
    @property
    def missing(self) -> str | None:
        """The claim a MissingRequiredClaimError names."""
    @property
    def not_json(self) -> int | None:
        """0 for a header that is not JSON, 1 for a payload. The refusal's text leaves out why."""
    @property
    def keys_stale(self) -> bool:
        """The JWKS must be read before this token can be checked."""
    @property
    def kid(self) -> bytes | None:
        """The kid a token with stale keys names, as UTF-8."""

def role_names(header: str) -> list[str]:
    """The roles an ``X-Provisa-Role`` value names: comma-separated, trimmed, each once, in order."""
