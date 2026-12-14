# Copyright (c) 2026 Kenneth Stott
# Canary: 1f005b86-7e4f-44ef-a9e7-b2b47e970cb4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An httpx failure turned into a client-facing message names its kind and address, never ending
at a colon: ``str()`` of a read timeout and of some connect errors is empty."""

from __future__ import annotations

import socket
import ssl

import httpx
import pytest

from provisa.api.errors import ApiError
from provisa.core.http_failure import describe_http_failure

_URL = "https://api.anthropic.com/v1/models"


def _request() -> httpx.Request:
    return httpx.Request("GET", _URL)


def _raised_from(exc: httpx.HTTPError, cause: BaseException) -> httpx.HTTPError:
    """``exc`` as httpx raises it: mapped from ``cause`` (``raise mapped from cause``)."""
    try:
        try:
            raise cause
        except BaseException as inner:
            raise exc from inner
    except httpx.HTTPError as outer:
        return outer


def test_read_timeout_with_empty_text_names_kind_and_address():
    exc = httpx.ReadTimeout("", request=_request())
    assert str(exc) == ""
    assert describe_http_failure(exc) == f"timed out waiting for a response from GET {_URL}"


def test_connect_error_with_empty_text_names_kind_and_address():
    exc = httpx.ConnectError("", request=_request())
    assert str(exc) == ""
    assert describe_http_failure(exc) == f"could not connect to GET {_URL}"


def test_connect_timeout():
    exc = httpx.ConnectTimeout("", request=_request())
    assert describe_http_failure(exc) == f"timed out connecting to GET {_URL}"


def test_connection_refused_read_from_the_os_error():
    exc = _raised_from(
        httpx.ConnectError("", request=_request()), ConnectionRefusedError(61, "Connection refused")
    )
    assert describe_http_failure(exc) == (
        f"the connection to GET {_URL} was refused ([Errno 61] Connection refused)"
    )


def test_name_not_resolved_read_from_the_os_error():
    exc = _raised_from(
        httpx.ConnectError("", request=_request()),
        socket.gaierror(8, "nodename nor servname provided, or not known"),
    )
    assert describe_http_failure(exc).startswith(f"the host name of GET {_URL} did not resolve (")


def test_tls_failure_read_from_the_ssl_error():
    exc = _raised_from(
        httpx.ConnectError("", request=_request()), ssl.SSLError(1, "CERTIFICATE_VERIFY_FAILED")
    )
    assert describe_http_failure(exc).startswith(f"the TLS handshake with GET {_URL} failed (")


def test_egress_proxy_refusing_the_address():
    exc = httpx.ProxyError("403 Forbidden", request=_request())
    assert describe_http_failure(exc) == (
        f"the egress proxy refused the connection to GET {_URL} (403 Forbidden)"
    )


def test_status_error_keeps_httpx_text():
    request = _request()
    response = httpx.Response(401, request=request)
    exc = httpx.HTTPStatusError(
        "Client error '401 Unauthorized'", request=request, response=response
    )
    assert describe_http_failure(exc) == "Client error '401 Unauthorized'"


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout("", request=_request()),
        httpx.ConnectError("", request=_request()),
    ],
    ids=["read-timeout", "connect-error"],
)
async def test_model_listing_failure_says_why(exc):
    """The Discover relationships dialog showed "anthropic model listing is unreachable:"."""
    from provisa.api.admin.ai_models_router import _run_model_listing

    async def fetch() -> list[str]:
        raise exc

    with pytest.raises(ApiError) as caught:
        await _run_model_listing("anthropic", fetch)
    detail = caught.value.detail
    assert not detail.rstrip().endswith(":"), detail
    assert _URL in detail
    assert detail.startswith("anthropic model listing is unreachable: ")


# -- no credential of the address in the text ------------------------------------------------------

_LOGIN_URL = "https://ci:PW-9'x@maven.internal:8443/a?version=2&api_key=KEY-9#top"
_SHOWN_URL = "https://maven.internal:8443/a?version=2#top"


def _login_request() -> httpx.Request:
    return httpx.Request("GET", _LOGIN_URL)


def _assert_no_credential(message: str) -> None:
    for secret in ("ci:", "PW-9", "KEY-9"):
        assert secret not in message, message
    assert "maven.internal" in message


_CAUSES = [
    ConnectionRefusedError(61, "Connection refused"),
    socket.gaierror(8, "nodename nor servname provided, or not known"),
    ssl.SSLError(1, "CERTIFICATE_VERIFY_FAILED"),
]


@pytest.mark.parametrize("cause", _CAUSES, ids=lambda cause: type(cause).__name__)
def test_connect_failure_names_the_address_without_its_login(cause):
    message = describe_http_failure(
        _raised_from(httpx.ConnectError("", request=_login_request()), cause)
    )
    _assert_no_credential(message)
    assert f"GET {_SHOWN_URL} " in message


@pytest.mark.parametrize(
    "kind",
    [
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.PoolTimeout,
        httpx.TimeoutException,
        httpx.ProxyError,
        httpx.RemoteProtocolError,
        httpx.ReadError,
        httpx.WriteError,
        httpx.UnsupportedProtocol,
        httpx.TooManyRedirects,
        httpx.DecodingError,
        httpx.CloseError,
    ],
    ids=lambda kind: kind.__name__,
)
def test_every_kind_names_the_address_without_its_login(kind):
    message = describe_http_failure(kind("", request=_login_request()))
    _assert_no_credential(message)
    assert f"GET {_SHOWN_URL}" in message
    # The exception's own text can carry an address too: this one, or another's.
    message = describe_http_failure(
        kind(
            f"{_login_request().url} via http://px:PW-9@proxy.internal:3128",
            request=_login_request(),
        )
    )
    _assert_no_credential(message)
    assert message.endswith(f"({_SHOWN_URL} via http://proxy.internal:3128)")


def _status_error(status: int, **kwargs) -> httpx.HTTPStatusError:
    """The error httpx itself builds: its text carries the address, and a redirect's target."""
    with pytest.raises(httpx.HTTPStatusError) as raised:
        httpx.Response(status, request=_login_request(), **kwargs).raise_for_status()
    return raised.value


@pytest.mark.parametrize("status", [101, 404, 503])
def test_status_error_names_the_address_without_its_login(status):
    exc = _status_error(status)
    assert "PW-9" in str(exc)
    message = describe_http_failure(exc)
    _assert_no_credential(message)
    assert f"for url '{_SHOWN_URL}'" in message
    assert str(status) in message


@pytest.mark.parametrize(
    ("location", "shown"),
    [
        ("https://u:PW-9@cdn.internal/b?token=KEY-9", "https://cdn.internal/b"),
        ("/b?token=KEY-9&v=1", "/b?v=1"),
    ],
    ids=["absolute", "relative"],
)
def test_redirect_status_error_names_its_target_without_a_credential(location, shown):
    message = describe_http_failure(_status_error(302, headers={"location": location}))
    _assert_no_credential(message)
    assert f"Redirect location: '{shown}'" in message


def test_a_token_alone_in_the_login_is_not_shown():
    exc = httpx.ReadTimeout("", request=httpx.Request("GET", "https://ghp_TOKEN@[::1]:8443/a"))
    assert describe_http_failure(exc) == (
        "timed out waiting for a response from GET https://[::1]:8443/a"
    )


def test_runtime_download_failure_does_not_show_the_registry_login(monkeypatch):
    """A caller end to end: a private registry that cannot be reached."""
    from provisa.runtime_deps import code_runtimes

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def get(url: str, **kwargs) -> httpx.Response:
        with httpx.Client(transport=httpx.MockTransport(refuse)) as client:
            return client.get(url)

    monkeypatch.setattr(httpx, "get", get)
    with pytest.raises(code_runtimes.RuntimeUnavailable) as failed:
        code_runtimes.fetch_https("https://ci:PW-9@maven.internal/a")
    assert str(failed.value) == (
        "failed to download: could not connect to GET https://maven.internal/a (refused)"
    )
