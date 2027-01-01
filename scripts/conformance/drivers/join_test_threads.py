# Copyright (c) 2026 Kenneth Stott
# Canary: ed9ff317-b8e8-4db4-b1f9-8301741931e0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A pytest plugin for a driver's own suite: what a test leaves behind ends inside that test's
report (REQ-1989).

Threads. pytest's threadexception plugin charges a thread's exception to whichever test is running
when it is collected, so a worker that raises just after its test ended fails the next test, a
different one each run. This joins the threads a test started, for at most ``BOUND_S``, before
that collection, and the exception lands on the test that started the worker.

Garbage. A test that fails before it closes its connection leaves it in its traceback's frames.
pytest keeps the traceback until the next test's call, and a reference cycle keeps it until the
garbage collector runs; the connection's ResourceWarning is then charged to the test running at
that moment. psycopg's test_check_connection fails holding one, and test_pgconn::test_weakref, the
next test to call gc.collect(), failed for it. This drops pytest's reference and collects before
the failed test's report ends. A test that did not fail is not collected after: a collection over
the suite's heap costs time, and its frames are already gone.

Nothing is caught or filtered: the exception or warning is reported as before, on its own test.

It is a function-scoped autouse fixture, not a hook. pytest's collections are ``trylast`` impls of
``pytest_runtest_teardown``, and the fixture's finalizer runs inside the runner's plain impl, so
after every fixture of the test has released its threads and before the collections. A plugin
named with ``-p`` registers after pytest's own, which makes its ``trylast`` impl run after the
collections (too late), and a ``tryfirst`` impl runs before the test's fixtures are finalized. The
fixture's set-up comes after the higher-scoped fixtures', whose threads are not the test's.

Loaded with ``-p join_test_threads``, its directory on PYTHONPATH (conformance-drivers.yml).
"""

# Requirements: REQ-1989

from __future__ import annotations

import gc
import sys
import threading
import time
from collections.abc import Generator, Iterator

import pytest

#: How long one test's threads are waited for, all together.
BOUND_S = 2.0

#: Where pytest's runner keeps the last failure of a call, for a debugger.
_LAST_FAILURE = ("last_type", "last_value", "last_traceback", "last_exc")

_failed = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item,
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Note on the test that its set-up or its call failed."""
    report = yield
    if report.failed:
        item.stash[_failed] = True
    return report


@pytest.fixture(autouse=True)
def _join_test_threads(request: pytest.FixtureRequest) -> Iterator[None]:
    """Wait, within the bound, for the threads started since this test's set-up; then, if the test
    failed, free what its traceback held."""
    before = set(threading.enumerate())
    yield
    deadline = time.monotonic() + BOUND_S
    for thread in set(threading.enumerate()) - before:
        thread.join(max(0.0, deadline - time.monotonic()))
    if _failed in request.node.stash:
        for name in _LAST_FAILURE:
            if hasattr(sys, name):
                delattr(sys, name)
        gc.collect()
