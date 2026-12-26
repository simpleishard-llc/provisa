# Copyright (c) 2026 Kenneth Stott
# Canary: 7be2a6d4-91c0-4a5f-b3d8-5e0c7f24a1b9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent embedded in an application on another site (REQ-2468).

Each agent lists the sites it may be embedded in, as a browser names them in ``Origin``: scheme,
host and port. :func:`elsewhere` tells a request of another site's page from one of Provisa's own,
by what a page cannot set itself, so ``X-Forwarded-Host`` is not read. The listing protects against
other sites; who the person is, their token says.
"""

# Requirements: REQ-2468

from __future__ import annotations

from collections.abc import Collection, Mapping
from urllib.parse import urlsplit

#: The format of the chat's requests and events (docs/embedded-agents.md), a whole number that
#: changes when a client written for the one before would break. The package states the same one.
CHAT_FORMAT = 1

_PORTS = {"http": 80, "https": 443}


def site(given: str) -> str:
    """``given`` as a browser names the site in ``Origin``; ValueError when it is not one site."""
    refusal = ValueError(
        f"{given!r} is not a site: write its scheme, host and port, as in https://app.example.com"
    )
    try:
        parts = urlsplit(given.strip())
        port = parts.port
    except ValueError:
        raise refusal from None
    host = parts.hostname
    if (
        parts.scheme not in _PORTS
        or not host
        or "*" in host
        or "@" in parts.netloc
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise refusal
    named = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{named}" + (
        "" if port in (None, _PORTS[parts.scheme]) else f":{port}"
    )


def elsewhere(headers: Mapping[str, str], own: Collection[str]) -> str | None:
    """The site whose page sent a request with ``headers``, or None for Provisa's own page and for
    what is no page: only a browser sends ``Origin``. ``own``: the addresses Provisa's pages are
    configured to be served at."""
    origin = headers.get("origin")
    if origin is None or headers.get("sec-fetch-site") == "same-origin":
        return None
    if urlsplit(origin).netloc == headers.get("host") or origin in own:
        return None
    return origin
