# Copyright (c) 2026 Kenneth Stott
# Canary: 66b8150b-e12e-447f-b44b-af8469f578e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""scripts/ci/check_published_bundles.py: each pinned bundle coordinate is asked for, by HEAD, and
one that does not answer is named (REQ-294, REQ-1989)."""

# Requirements: REQ-294, REQ-1989

from __future__ import annotations

import importlib.util
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from provisa.runtime_deps import pgwire_bundle_digests, pgwire_bundles

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).parents[2] / "scripts/ci/check_published_bundles.py"
_spec = importlib.util.spec_from_file_location("check_published_bundles", _SCRIPT)
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


class _Repository:
    def __init__(self) -> None:
        self.refusals = 0
        self.missing = ""
        self.asked: list[str] = []
        repo = self

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self) -> None:
                repo.asked.append(self.path.rsplit("/", 1)[-1])
                if repo.refusals:
                    repo.refusals -= 1
                    self.send_response(429)
                    self.send_header("Retry-After", "0")
                elif repo.missing and repo.missing in self.path:
                    self.send_response(404)
                else:
                    self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None: ...

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def repository(monkeypatch) -> Iterator[_Repository]:
    repo = _Repository()
    url = f"http://127.0.0.1:{repo.server.server_address[1]}"
    monkeypatch.setenv("PROVISA_MAVEN_REPOSITORY", url)
    yield repo
    repo.server.shutdown()
    repo.server.server_close()


def test_every_coordinate_pinned_for_this_platform_is_asked_for_once(repository):
    assert check.main() == 0
    variant = pgwire_bundles.bundle_variant()
    pinned = [n for n in pgwire_bundle_digests.BUNDLE_SHA256 if f"-{variant}-" in n]
    assert sorted(repository.asked) == sorted(pinned)


def test_a_coordinate_that_does_not_answer_is_named(repository, capsys):
    repository.missing = "pgwire-splunk"
    assert check.main() == 1
    [line] = capsys.readouterr().err.splitlines()
    assert "pgwire-splunk" in line and line.endswith("HTTP 404")


def test_a_rate_limit_is_waited_out(repository):
    repository.refusals = 3
    assert check.main() == 0


def test_a_repository_that_keeps_rate_limiting_fails_by_name(repository, capsys):
    repository.refusals = 1000
    assert check.main() == 1
    assert "::error::" in capsys.readouterr().err
    assert len(repository.asked) == check.MAX_RETRIES + 1
