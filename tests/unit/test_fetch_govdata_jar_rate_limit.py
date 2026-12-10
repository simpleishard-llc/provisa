# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2b9e41-3c5a-4f08-a6d1-9e4c0b7a2f35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""scripts/ci/fetch_govdata_jar.py waits out a Maven 429 for its Retry-After and, when the
repository keeps refusing, fails naming the URL, the status and the rate limiting."""

from __future__ import annotations

import hashlib
import importlib.util
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from provisa.runtime_deps import rate_limit

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "fetch_govdata_jar.py"
_JAR = b"jar-bytes"


def _script():
    spec = importlib.util.spec_from_file_location("fetch_govdata_jar", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _serve(refusals: int):
    state = {"hits": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 -- the http.server hook
            state["hits"] += 1
            if state["hits"] <= refusals:
                self.send_response(429)
                self.send_header("Retry-After", "2")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(_JAR)))
            self.end_headers()
            self.wfile.write(_JAR)

        def log_message(self, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


@pytest.fixture
def served(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(rate_limit.time, "sleep", slept.append)
    made = []

    def _make(refusals: int):
        server, state = _serve(refusals)
        made.append(server)
        module = _script()
        monkeypatch.setattr(
            module.trino_plugins, "_TRINO_PLUGIN_MAVEN", f"http://127.0.0.1:{server.server_port}"
        )
        monkeypatch.setattr(module, "SHA256", hashlib.sha256(_JAR).hexdigest())
        return module, state, slept

    yield _make
    for server in made:
        server.shutdown()
        server.server_close()


def test_429_then_200_downloads_after_the_retry_after(tmp_path, served):
    module, state, slept = served(2)
    assert module.main(str(tmp_path / "govdata.jar")) == 0
    assert (tmp_path / "govdata.jar").read_bytes() == _JAR
    assert slept == [2, 2] and state["hits"] == 3


def test_exhausted_retries_fail_naming_url_status_and_rate_limiting(tmp_path, served, capsys):
    module, _state, slept = served(100)
    assert module.main(str(tmp_path / "govdata.jar")) == 1
    err = capsys.readouterr().err
    assert "govdata-0.131.1.jar" in err and "HTTP 429" in err and "Maven is rate-limiting" in err
    assert len(slept) == rate_limit.MAX_RETRIES
