# Copyright (c) 2026 Kenneth Stott
# Canary: 3a12105b-18b4-457b-b841-796209e422e5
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
from starlette.datastructures import Headers

POLICY: dict[str, Any] = {
    "allow_origins": ["*"],
    "allow_credentials": True,
    "allow_methods": ["*"],
    "allow_headers": ["*"],
}


async def _nothing(_scope: Any, _receive: Any, _send: Any) -> None:
    raise RuntimeError("the policy's headers are read from this middleware; it serves nothing")


def headers_to(
    origin: str, headers: list[tuple[bytes, bytes]]
) -> list[tuple[bytes, bytes]]:  # REQ-2404
    """An answer's ``headers`` with what the middleware adds for a page of ``origin``, for the
    compiled adapter, which answers such a request without it."""
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    answer = {"type": "http.response.start", "status": 200, "headers": list(headers)}
    policy = CORSMiddleware(_nothing, **POLICY)
    answering = policy.send(answer, send, Headers({"Origin": origin}))
    try:
        answering.send(None)
    except StopIteration:
        return sent[0]["headers"]
    raise RuntimeError("the policy waits for something before it answers")
