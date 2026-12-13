# Copyright (c) 2026 Kenneth Stott
# Canary: ea0ca276-0c48-4a0e-bc2a-6b0306ccf00f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an httpx failure was, in words a client can act on.

``str()`` of an httpx error is the text of the exception it was mapped from, and that is often
empty: a read timeout, and some connect failures, carry no message at all. A message built as
``f"... unreachable: {exc}"`` then ends at the colon. :func:`describe_http_failure` names the
failure kind from the exception's type (and, for a connect failure, the OS error under it) and
the address the request went to, and adds the exception's own text only when there is some.

An address can carry a credential, in its login or in its query, so every address in the message
is shown without one, those in httpx's own text included (REQ-1575).
"""

# Requirements: REQ-1575

from __future__ import annotations

import math
import re
import socket
import ssl
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

from provisa.core.url_redaction import redact_url_password  # REQ-1575

if TYPE_CHECKING:
    import httpx


def retry_after_seconds(resp: httpx.Response) -> int | None:
    """The seconds an answer's Retry-After asks to wait (delay-seconds or an HTTP date), rounded
    up; None when it names none."""
    value = resp.headers.get("Retry-After")
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        # RFC 9110 10.2.3: neither delay-seconds nor an HTTP date, so it names no wait; the
        # caller refuses or fails rather than guessing one.
        return None
    return max(0, math.ceil((when - datetime.now(timezone.utc)).total_seconds()))


def _chain(exc: BaseException) -> list[BaseException]:
    """``exc`` and every exception it was raised from or during, outermost first."""
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen:
        seen.append(current)
        current = current.__cause__ or current.__context__
    return seen


def _refused(exc: BaseException) -> bool:
    """``exc`` is a refused connection: the OS error itself, or a group of connect attempts
    (anyio tries each address a name resolves to) every one of which was refused."""
    if isinstance(exc, ConnectionRefusedError):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return all(connection_refused(sub) for sub in exc.exceptions)
    return False


def connection_refused(exc: BaseException) -> bool:
    """Whether ``exc`` -- or what it was raised from -- is a refused connection: nothing listens
    at the address. Every other failure, a timeout or a reset included, is not."""
    return any(_refused(cause) for cause in _chain(exc))


def _connect_kind(chain: list[BaseException], url: str) -> str:
    """The kind of a connect failure, read from the OS error httpx mapped it from."""
    for cause in chain:
        if isinstance(cause, socket.gaierror):
            return f"the host name of {url} did not resolve"
        if _refused(cause):
            return f"the connection to {url} was refused"
        if isinstance(cause, ssl.SSLError):
            return f"the TLS handshake with {url} failed"
    return f"could not connect to {url}"


def _kind(exc: httpx.HTTPError, chain: list[BaseException], url: str) -> str:
    import httpx

    # Subclasses before their bases: ConnectTimeout is a TimeoutException, ProxyError a
    # TransportError, and so on.
    kinds: list[tuple[type[httpx.HTTPError], str]] = [
        (httpx.ConnectTimeout, f"timed out connecting to {url}"),
        (httpx.ReadTimeout, f"timed out waiting for a response from {url}"),
        (httpx.WriteTimeout, f"timed out sending the request to {url}"),
        (httpx.PoolTimeout, f"timed out waiting for a free connection to {url}"),
        (httpx.TimeoutException, f"timed out reaching {url}"),
        (httpx.ProxyError, f"the egress proxy refused the connection to {url}"),
        (httpx.RemoteProtocolError, f"{url} closed the connection or answered malformed HTTP"),
        (httpx.ReadError, f"the connection to {url} broke while reading the response"),
        (httpx.WriteError, f"the connection to {url} broke while sending the request"),
        (httpx.UnsupportedProtocol, f"{url} names a protocol the client does not speak"),
        (httpx.TooManyRedirects, f"{url} redirected too many times"),
        (httpx.DecodingError, f"the response from {url} could not be decoded"),
    ]
    if isinstance(exc, httpx.ConnectError):
        return _connect_kind(chain, url)
    for kind, text in kinds:
        if isinstance(exc, kind):
            return text
    return f"{type(exc).__name__} reaching {url}"


#: The login of an address: what stands before the last ``@`` of its authority.
_LOGIN = re.compile(r"(?<=://)[^\s/?#]*@")
#: An address inside running text. Its login may hold a quote, which ends the rest of it.
_ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://(?:[^\s/?#]*@)?[^\s'\"<>]*")


def _shown_address(url: str) -> str:
    """``url`` without its login and without each query parameter whose name says it holds a
    credential. The login goes whole: a token can stand in it as the user, with no password."""
    head, mark, query = _LOGIN.sub("", url).partition("?")
    return f"{head}{redact_url_password(mark + query)}" if mark else head


def _shown_text(text: str, request: httpx.Request, location: str | None = None) -> str:
    """``text`` with every address in it as :func:`_shown_address` gives it. The request's own
    and a redirect's target are known whole, so they go first: the target may be relative, and
    either may hold a character that ends an address in running text."""
    for address in (str(request.url), location):
        if address:
            text = text.replace(address, _shown_address(address))
    return _ADDRESS.sub(lambda match: _shown_address(match.group(0)), text)


def describe_http_failure(exc: httpx.HTTPError) -> str:
    """What ``exc`` was and the address it happened at; never empty.

    An HTTP status error keeps httpx's own text (the status and the URL). Any other failure is
    named by kind and address, with the first non-empty text along its cause chain in
    parentheses, when there is one. ``exc.request`` is set on every error an httpx client raises
    (``httpx._exceptions.request_context``), so the address is always there to name. No address
    in the text carries its login or a credential of its query.
    """
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        return _shown_text(str(exc), exc.request, exc.response.headers.get("location"))
    request = exc.request
    url = f"{request.method} {_shown_address(str(request.url))}"
    chain = _chain(exc)
    kind = _kind(exc, chain, url)
    detail = next((str(cause) for cause in chain if str(cause)), "")
    return f"{kind} ({_shown_text(detail, request)})" if detail else kind
