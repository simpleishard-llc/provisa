# Copyright (c) 2026 Kenneth Stott
# Canary: b5828501-7faa-4949-b7eb-7fd1d6c495bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""urllib3, which requests uses, logs the target of each request; no query in it may reach a log.

Each test sends a real request to a server of its own on loopback and reads what urllib3 logged."""

from __future__ import annotations

import logging
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
import urllib3

import provisa  # noqa: F401 - importing it installs the filter

FAKE_KEY = "fake-key-0000"  # a fixed fake value, never a real credential
QUERY = f"api_key={FAKE_KEY}&page=2"


class _Handler(BaseHTTPRequestHandler):
    """``/old`` redirects to ``/new`` with a credential in its query, ``/busy`` answers 503."""

    protocol_version = "HTTP/1.1"
    seen: list[str]

    def do_GET(self) -> None:
        self.seen.append(self.path)
        path = self.path.partition("?")[0]
        self.send_response({"/old": 302, "/busy": 503}.get(path, 200))
        if path == "/old":
            self.send_header("Location", f"/new?token={FAKE_KEY}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """The server's own access log is not under test."""


@pytest.fixture
def server() -> Iterator[tuple[int, list[str]]]:
    """The port of a running server, and the targets it was asked for."""
    seen: list[str] = []
    handler = type("Handler", (_Handler,), {"seen": seen})
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        try:
            yield httpd.server_address[1], seen
        finally:
            httpd.shutdown()
            thread.join()


@pytest.fixture
def urllib3_records(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.DEBUG, logger="urllib3")
    return caplog


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("urllib3")]
    assert all(FAKE_KEY not in line for line in lines), lines
    return lines


@pytest.mark.parametrize(
    ("target", "shown"),
    [
        (f"/v1/items?{QUERY}", "/v1/items"),
        (f"/it's/p?{QUERY}", "/it's/p"),
        (f"/p?api_key=ab'{FAKE_KEY}", "/p"),
        ("/v1/items", "/v1/items"),
    ],
    ids=["query", "quote-in-path", "quote-in-value", "no-query"],
)
def test_requests_logs_target_without_query(
    server: tuple[int, list[str]],
    urllib3_records: pytest.LogCaptureFixture,
    target: str,
    shown: str,
) -> None:
    port, seen = server
    with requests.Session() as session:
        session.trust_env = False
        session.get(f"http://127.0.0.1:{port}{target}", timeout=10)
    assert f'http://127.0.0.1:{port} "GET {shown} HTTP/1.1" 200 0' in _lines(urllib3_records)
    # The request itself is untouched: the query still goes to the source.
    assert seen == [target]


def test_pool_manager_redirect_logs_no_query(
    server: tuple[int, list[str]], urllib3_records: pytest.LogCaptureFixture
) -> None:
    port, seen = server
    base = f"http://127.0.0.1:{port}"
    with urllib3.PoolManager() as pool:
        pool.request("GET", f"{base}/old?{QUERY}", timeout=10)
    assert f"Redirecting {base}/old -> {base}/new" in _lines(urllib3_records)
    assert seen == [f"/old?{QUERY}", f"/new?token={FAKE_KEY}"]


def test_connection_pool_redirect_logs_no_query(
    server: tuple[int, list[str]], urllib3_records: pytest.LogCaptureFixture
) -> None:
    port, _seen = server
    with urllib3.HTTPConnectionPool("127.0.0.1", port) as pool:
        pool.request("GET", f"/old?{QUERY}", timeout=10)
    assert "Redirecting /old -> /new" in _lines(urllib3_records)


def test_retry_after_an_answer_logs_no_query(
    server: tuple[int, list[str]], urllib3_records: pytest.LogCaptureFixture
) -> None:
    port, seen = server
    retries = urllib3.Retry(1, status_forcelist=[503], raise_on_status=False)
    with urllib3.HTTPConnectionPool("127.0.0.1", port) as pool:
        pool.request("GET", f"/busy?{QUERY}", retries=retries, timeout=10)
    lines = _lines(urllib3_records)
    assert "Retry: /busy" in lines
    assert any(line.startswith("Incremented Retry for (url='/busy'): Retry(") for line in lines)
    assert len(seen) == 2


def test_retry_after_a_broken_connection_warns_without_query(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """This one is a WARNING: it reaches a log at the default level."""
    with socket.socket() as bound:  # bound and not listening: a connection to it is refused
        bound.bind(("127.0.0.1", 0))
        with urllib3.HTTPConnectionPool("127.0.0.1", bound.getsockname()[1]) as pool:
            with pytest.raises(urllib3.exceptions.MaxRetryError):
                pool.request("GET", f"/v1/items?{QUERY}", retries=urllib3.Retry(1), timeout=10)
    warned = [line for line in _lines(caplog) if line.startswith("Retrying (Retry(total=0")]
    assert len(warned) == 1
    assert warned[0].endswith(": /v1/items")
