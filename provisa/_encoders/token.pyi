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
    an HS256 secret's bytes, or an RS256 public key as DER SubjectPublicKeyInfo. ValueError for an
    algorithm Provisa does not accept, and for no key."""

    def __new__(
        cls,
        generation: int,
        keys: list[tuple[str | None, str, bytes]],
        *,
        keys_valid_until: int | None = None,
        audience: list[str] | None = None,
        issuer: str | None = None,
        required: list[str] = ...,
        leeway_s: int = 0,
    ) -> Rules: ...
    @property
    def generation(self) -> int: ...
