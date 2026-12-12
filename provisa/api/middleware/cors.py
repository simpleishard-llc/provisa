# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The cross-origin policy of every HTTP answer (REQ-1916): a UI one node serves calls another."""

# Requirements: REQ-1916, REQ-2404

from __future__ import annotations

from typing import Any

from fastapi.middleware.cors import CORSMiddleware

POLICY: dict[str, Any] = {
    "allow_origins": ["*"],
    "allow_credentials": True,
    "allow_methods": ["*"],
    "allow_headers": ["*"],
}


async def _nothing(_scope: Any, _receive: Any, _send: Any) -> None:
    raise RuntimeError("the policy's headers are read from this middleware; it serves nothing")


def simple_headers() -> list[tuple[bytes, bytes]]:
    """What the middleware adds to the answer of a request with an Origin and no Cookie, for the
    compiled adapter, which answers such a request without it (REQ-2404)."""
    policy = CORSMiddleware(_nothing, **POLICY)
    return [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in policy.simple_headers.items()
    ]
