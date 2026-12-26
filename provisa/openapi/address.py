# Copyright (c) 2026 Kenneth Stott
# Canary: 8c41d2f7-5e3a-4b19-a6d0-2f9e7c1b3a58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An API's address and an operation's path, joined so the path can never change the host.

A spec's path is put after the source's address, or after the server an operation declares. Written
without its leading "/", or with what an address reads as a host, it would move the call to another
host: ``https://db.example.com`` and ``.evil.example/x`` are ``db.example.com.evil.example``. Every
call joins the two here, and the joined address is refused when its scheme, host or port is not the
address's (REQ-2457: a credential is sent only to the host it was saved for).
"""

# Requirements: REQ-2457

from __future__ import annotations


class AddressChanged(ValueError):
    """A path that would send the call to another host than its address's."""

    code = "openapi.path_changes_host"

    def __init__(self, address: str, path: str) -> None:
        super().__init__(
            f"the path {path!r} would change the host of {address!r}: a spec's path starts with "
            "'/' and names no host"
        )
        self.address = address
        self.path = path


def _origin(address: str) -> tuple[str, str, int | None] | None:
    import httpx

    try:
        url = httpx.URL(address)
    except httpx.InvalidURL:
        return None
    return (url.scheme, url.host, url.port) if url.host else None


def joined(address: str, path: str) -> str:
    """``path`` after ``address``: an absolute address keeps its scheme, host and port, and a
    relative one (a server written ``/v1``) stays a path. Raises :class:`AddressChanged`."""
    if not path.startswith("/"):
        raise AddressChanged(address, path)
    whole = address.rstrip("/") + path
    if "://" not in address:
        if not address.startswith("/") or address.startswith("//") or whole.startswith("//"):
            raise AddressChanged(address, path)
        return whole
    origin = _origin(address)
    if origin is None or _origin(whole) != origin:
        raise AddressChanged(address, path)
    return whole
