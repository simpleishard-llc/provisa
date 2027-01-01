# Copyright (c) 2026 Kenneth Stott
# Canary: dc65907b-a908-480f-8005-7e27cf29b0f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1882, REQ-2404: keeping a read starts no thread on the request's thread.

The first kept read of a source, or of the engine, opens its line (``kept_reads.Lines.line``),
whose threads serve the compiled adapter's later runs. Those threads outlive the request that
kept the read and run none of its work, so the request leaves starting them to the background
work it detaches (``connection_loop.spawn_background``) and never waits for them (nightly
integration run 51940760688: ``test_request_thread_exclusivity_e2e`` saw the request start them)."""

# Requirements: REQ-1882, REQ-2404

from __future__ import annotations

import threading
import time

import pytest

from provisa._encoders import http_graphql
from provisa.api import kept_reads

pytestmark = [pytest.mark.unit]


class _Driver:
    _ACQUIRE_TIMEOUT = 30.0
    pool_max = 3
    is_connected = True


def test_a_line_is_opened_with_no_thread_started_on_the_caller(monkeypatch):
    real_start = threading.Thread.start
    started: list[tuple[str, int]] = []

    def start(self: threading.Thread) -> None:
        started.append((self.name, threading.get_ident()))
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    lines = kept_reads.Lines(http_graphql.Adapter("secret"))
    driver = _Driver()
    caller = threading.get_ident()
    try:
        line = lines.line(driver, "src")
        assert lines.line(driver, "src") is line  # one line per open driver
        names = {f"http-graphql-src-{n}" for n in range(_Driver.pool_max)}
        # The background pool may start a worker for the detached work as it is submitted: that
        # is the sanctioned hand-off (connection_loop._submit), not the line's own threads.
        on_caller = [name for name, ident in started if ident == caller and name in names]
        assert on_caller == [], on_caller
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            alive = {t.name for t in threading.enumerate() if t.name in names}
            if alive == names:
                break
            time.sleep(0.01)
        assert alive == names, alive
        serving = {name for name, ident in started if name in names}
        assert serving == names, serving
        assert not line.closed
    finally:
        lines.close_all()
    assert line.closed
