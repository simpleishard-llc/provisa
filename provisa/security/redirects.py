# Copyright (c) 2026 Kenneth Stott
# Canary: 52cda9c8-5883-4724-9de9-0e5e898edc42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A credential goes to the host it was sent to, and not to the one that host points at.

httpx follows a redirect with the request's own headers and drops ``Authorization`` alone when the
host changes, so a key in a header of another name (``X-Api-Key``) would reach whatever host the
first one names. A client that follows redirects with a source's credential is built with
:func:`credential_hooks`.
"""

# Requirements: REQ-2457

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    import httpx

#: The headers a request says no secret in, which a redirect to another host keeps.
_NO_SECRET = frozenset({"accept", "accept-encoding", "content-type", "user-agent"})


def _left_behind(url: str, headers: Iterable[str], request: "httpx.Request") -> None:
    first = urlsplit(url)
    # The Host header, not the address: a sandbox org's request goes to its host's checked address.
    host = urlsplit(f"//{request.headers['host']}").hostname
    downgraded = first.scheme == "https" and request.url.scheme != "https"
    if host == first.hostname and not downgraded:
        return
    for name in headers:
        if name.lower() not in _NO_SECRET:
            request.headers.pop(name, None)


def credential_hooks(
    url: str, headers: Mapping[str, str], checks: Mapping[str, list[Any]], *, sync: bool
) -> dict[str, list[Any]]:
    """The event hooks of a client that asks ``url`` with ``headers``: a request to another host,
    or to the same one no longer over TLS, goes without them. ``checks``: the client's other hooks
    (``sandbox_egress.http_event_hooks``), run after, on the address as named."""
    names = tuple(headers)

    def strip(request: "httpx.Request") -> None:
        _left_behind(url, names, request)

    async def astrip(request: "httpx.Request") -> None:
        _left_behind(url, names, request)

    return {**checks, "request": [strip if sync else astrip, *checks.get("request", [])]}
