# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1d8a52-94be-4f0e-a3d6-5e20b9c7f418
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006, REQ-1905: opening a control-plane connection is bounded.

The connect runs in a section the request's deadline does not interrupt (``bounded_connection``),
so a server that takes the TCP connection and never answers held its caller for psycopg's own 130
seconds, past the request's budget."""

# Requirements: REQ-1905, REQ-2006

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator

import pytest
from sqlalchemy.exc import OperationalError

from provisa.core import database, settings_catalog

#: Past the connect's bound, short of the default request timeout.
_ENDED_WITHIN_S = 20.0


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port whose listener never accepts: the kernel completes the TCP connection, and nothing
    ever answers on it."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        yield listener.getsockname()[1]


@pytest.mark.parametrize("query", ["", "?connect_timeout=2"], ids=["ours", "the-operators"])
def test_a_stalled_connect_fails_by_name_within_its_bound(silent_port: int, query: str) -> None:
    engine = database.create_engine_from_url(
        f"postgresql://u:p@127.0.0.1:{silent_port}/db{query}", pool_size=1, max_overflow=0
    )
    failures: list[BaseException] = []

    def checkout() -> None:
        try:
            with database.bounded_connection(engine):
                pass
        except BaseException as exc:  # handed to the test's thread, which asserts on it
            failures.append(exc)

    caller = threading.Thread(target=checkout, daemon=True)
    began = time.monotonic()
    caller.start()
    caller.join(_ENDED_WITHIN_S)
    took = time.monotonic() - began
    assert not caller.is_alive(), f"the connect was still waiting after {took:.0f}s"
    (failure,) = failures
    assert isinstance(failure, OperationalError)
    assert "timeout" in str(failure)
    bound = 2 if query else database.CONNECT_TIMEOUT_S
    assert bound - 1 <= took < bound + 5
    # The slot was given back: the pool of one is not lost to the failed checkout.
    with database.checkout_wait(0.1), database._gate_for(engine).slot():
        pass


def test_the_bound_leaves_a_request_most_of_its_budget() -> None:
    (default,) = [s.default for s in settings_catalog.DECLARED if s.key == "limits.request_timeout"]
    assert database.CONNECT_TIMEOUT_S * 3 <= min(default, database._POOL_WAIT_S)
