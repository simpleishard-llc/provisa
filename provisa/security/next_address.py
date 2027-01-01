# Copyright (c) 2026 Kenneth Stott
# Canary: f2c687cf-0a62-4a4d-9288-89d1ce6fe4ca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An address a source's own answer gives: its next page, a started operation, an upload's place.

It is followed with the source's credential only when it is the source's own server: the same
scheme, host and port. Each address is compared with the source's own, never with the page before
it, so a page back at the source carries the credential again. A request sent without it that is
refused says so (:func:`withheld`). The Rust worker's twins are ``Url::same_server``
(rust/connectors/src/url.rs) and ``withheld`` (rust/connectors/src/http.rs).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

#: The headers a request says no secret in, which one to another server keeps.
_NO_SECRET = frozenset({"accept", "accept-encoding", "content-type", "user-agent"})
_PORTS = {"http": 80, "https": 443}


def same_server(source: str, address: str) -> bool:
    """Whether ``address`` is at ``source``'s own scheme, host and port, read as httpx, which
    makes the requests, reads them."""
    import httpx

    def server(url: httpx.URL) -> tuple[str, str, int | None]:
        return url.scheme, url.host, url.port or _PORTS.get(url.scheme)

    return server(httpx.URL(source)) == server(httpx.URL(address))


def server_of(address: str) -> str:
    """``address``'s scheme, host and port alone: what a message may show of an address whose path
    lets whoever has it in."""
    import httpx

    url = httpx.URL(address)
    return f"{url.scheme}://{url.netloc.decode('ascii')}"


def headers_for(source: str, address: str, headers: Mapping[str, str]) -> dict[str, str]:
    """``headers``, those of a request to ``source``, as one to ``address`` carries them: whole at
    the source's own server, else only those that say no secret."""
    if same_server(source, address):
        return dict(headers)
    return {name: value for name, value in headers.items() if name.lower() in _NO_SECRET}


def withheld(
    source: str, address: str, headers: Mapping[str, str], status: int, *, fixed: bool = False
) -> str | None:
    """What the refusal ``status`` of a request to ``address`` adds when :func:`headers_for` kept
    ``headers``'s credential from it: that it was withheld, why, and what to set, which is nothing
    where ``source`` is ``fixed``, a service at one public address. None when none was withheld, or
    the status does not ask for one."""
    if status not in (401, 403):
        return None
    sent = headers_for(source, address, headers)
    kept = [name for name in headers if name not in sent]
    if not kept:
        return None
    own = server_of(source)
    said = (
        f"the credential ({', '.join(kept)}) was withheld from this request: {server_of(address)}"
    )
    if fixed:
        return f"{said} is not {own}, the only address it is sent to"
    return (
        f"{said} is not {own}, the configured address. If both are the same service, set the "
        "configured address to the one its answers name, or have the service (behind a proxy, its "
        f"forwarded host and scheme settings) name {own}"
    )


def raise_if_withheld(
    source: str,
    address: str,
    headers: Mapping[str, str],
    response: httpx.Response,
    *,
    fixed: bool = False,
) -> None:
    """Raise the refusal ``response`` of the request to ``address`` with what :func:`withheld` says
    of it, when it says anything: for a reader that otherwise raises httpx's own status error. It is
    the error's note too, for a caller that words the refusal itself."""
    import httpx

    said = withheld(source, address, headers, response.status_code, fixed=fixed)
    if said is not None:
        refused = httpx.HTTPStatusError(
            f"{server_of(address)} answered {response.status_code}; {said}",
            request=response.request,
            response=response,
        )
        refused.add_note(said)
        raise refused
