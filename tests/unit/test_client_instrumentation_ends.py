# Copyright (c) 2026 Kenneth Stott
# Canary: b7c4e19d-2f60-4a83-9d15-6e08a3f7c2b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No module leaves the next one a traced httpx client (REQ-2404; tests/conftest.py
``_client_instrumentation_ends_with_its_module``): an application built in the test process has
OpenTelemetry send a ``traceparent`` with every httpx request of the process, and the compiled
adapter leaves a request that carries one to Python, so a later module's test found no read kept."""

# Requirements: REQ-2404

from __future__ import annotations

import pytest

pytest_plugins = ("pytester",)

_CONFTEST = (
    "from tests.conftest import _client_instrumentation_ends_with_its_module  # noqa: F401\n"
)

_SENT = """
import http.server
import threading

import httpx
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace import TracerProvider


def sent():
    names = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            names.extend(name.lower() for name in self.headers)
            self.send_response(200)
            self.send_header("content-length", "0")
            self.end_headers()

    with http.server.HTTPServer(("127.0.0.1", 0), Server) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        with httpx.Client() as client:
            client.get(f"http://127.0.0.1:{server.server_port}/")
    return names
"""

_INSTRUMENTS = (
    _SENT
    + """

def test_an_application_instruments_the_process():
    HTTPXClientInstrumentor().instrument(tracer_provider=TracerProvider())
    assert "traceparent" in sent()
"""
)

_NEXT = (
    _SENT
    + """

def test_the_next_modules_client_sends_no_trace():
    names = sent()
    assert "host" in names and "traceparent" not in names
"""
)


def test_a_modules_httpx_instrumentation_is_not_left_to_the_next(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(test_a_instruments=_INSTRUMENTS, test_b_next=_NEXT)

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    result.assert_outcomes(passed=2)
