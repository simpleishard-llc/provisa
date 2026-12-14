# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2b9e41-3c5a-4f08-a6d1-9e4c0b7a2f35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""scripts/ci/fetch_govdata_jar.py waits out a Maven 429 for its Retry-After, and a 404 for the
published jar, and fails naming the URL and the status when the repository keeps refusing. A jar
already there, as the Actions cache restores it, is checked and not asked for again. The tests' own
pinned jars (tests/maven_jars.py) are fetched by the same function."""

from __future__ import annotations

import hashlib
import importlib.util
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from provisa.core import demo_spark
from provisa.runtime_deps import rate_limit
from provisa.sparql import reasoner_bundle
from tests import maven_jars

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "fetch_govdata_jar.py"
_JAR = b"jar-bytes"


def _script():
    spec = importlib.util.spec_from_file_location("fetch_govdata_jar", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _serve(refusals: int, status: int = 429):
    state = {"hits": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 -- the http.server hook
            state["hits"] += 1
            if state["hits"] <= refusals:
                self.send_response(status)
                if status == 429:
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

    def _make(refusals: int, status: int = 429):
        server, state = _serve(refusals, status)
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
    assert "govdata-0.131.1.jar" in err and "HTTP 429" in err and "rate-limiting" in err
    assert len(slept) == rate_limit.MAX_RETRIES


def test_a_404_for_the_published_jar_is_waited_out(tmp_path, served):
    """Run 49200873062 was answered 404 at 02:58 UTC, run 49202662241 was given the jar at 03:13."""
    module, state, slept = served(2, 404)
    assert module.main(str(tmp_path / "govdata.jar")) == 0
    assert (tmp_path / "govdata.jar").read_bytes() == _JAR
    assert len(slept) == 2 and state["hits"] == 3


def test_a_404_that_never_clears_fails_naming_the_address_after_the_bounded_waits(
    tmp_path, served, capsys
):
    module, state, slept = served(100, 404)
    assert module.main(str(tmp_path / "govdata.jar")) == 1
    err = capsys.readouterr().err
    assert "/govdata/0.131.1/govdata-0.131.1.jar: HTTP 404" in err and "rate-limiting" not in err
    assert len(slept) == rate_limit.MAX_RETRIES and state["hits"] == rate_limit.MAX_RETRIES + 1
    assert sum(slept) <= rate_limit.MAX_TOTAL_WAIT
    assert list(tmp_path.iterdir()) == []


def test_a_403_is_not_waited_on(tmp_path, served, capsys):
    module, state, slept = served(100, 403)
    assert module.main(str(tmp_path / "govdata.jar")) == 1
    assert "HTTP 403" in capsys.readouterr().err
    assert state["hits"] == 1 and slept == []


def test_the_restored_jar_is_checked_and_not_fetched(tmp_path, served):
    module, state, _slept = served(0)
    dest = tmp_path / "govdata.jar"
    dest.write_bytes(_JAR)
    assert module.main(str(dest)) == 0
    assert state["hits"] == 0


def test_a_restored_jar_with_other_bytes_is_refused_by_name(tmp_path, served, capsys):
    module, state, _slept = served(0)
    dest = tmp_path / "govdata.jar"
    dest.write_bytes(b"other bytes")
    assert module.main(str(dest)) == 1
    err = capsys.readouterr().err
    assert str(dest) in err and hashlib.sha256(_JAR).hexdigest() in err
    assert state["hits"] == 0


def test_a_download_with_other_bytes_is_refused_and_leaves_no_jar(tmp_path, served, monkeypatch):
    module, _state, _slept = served(0)
    monkeypatch.setattr(module, "SHA256", "0" * 64)
    assert module.main(str(tmp_path / "govdata.jar")) == 1
    assert list(tmp_path.iterdir()) == []


def test_the_cache_key_is_the_pinned_sum():
    module = _script()
    assert module.key() == f"maven-jars-govdata-{module.SHA256}"


def test_the_suites_cache_key_moves_with_any_jars_sum(monkeypatch):
    before = maven_jars.key()
    first, *rest = maven_jars.JARS
    monkeypatch.setattr(maven_jars, "JARS", (maven_jars.PinnedJar(first.url, "0" * 64), *rest))
    assert maven_jars.key() != before


def test_the_suite_keeps_every_maven_jar_the_app_fetches_in_its_tests():
    """The demo cluster's Delta Lake and the sparql reasoner's dependencies, at the app's own pins;
    no two jars of the set share a file name."""
    kept = {(j.url, j.sha256) for j in maven_jars.JARS}
    assert {(j.url, j.sha256) for j in (*demo_spark.DELTA_JARS, *reasoner_bundle.JARS)} <= kept
    assert len({j.name for j in maven_jars.JARS}) == len(maven_jars.JARS)


def test_no_integration_test_names_a_maven_central_file_of_its_own():
    """A jar fetched past tests/maven_jars.py is neither cached, checked nor waited for."""
    tests = Path(__file__).resolve().parents[1]
    for tier in ("integration", "e2e", "steps"):
        for path in (tests / tier).rglob("*.py"):
            assert "repo1.maven.org" not in path.read_text(), path
