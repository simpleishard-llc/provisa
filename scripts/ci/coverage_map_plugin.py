# Copyright (c) 2026 Kenneth Stott
# Canary: fabc273c-1271-492b-9ee4-da6059b97606
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The coverage map run's pytest plugin (``-p coverage_map_plugin``, nightly-main.yml coverage-map).

Coverage per test (``--cov-context=test``) clears the collector's data at every test, so the
tracer takes coverage.py's data lock (``Collector.lock_data``, a Python function) on the first
line of every file in every test. tests/unit/test_request_deadline_raise.py raises into a thread
at arbitrary instants (``PyThreadState_SetAsyncExc``, the request watchdog, REQ-1905): a raise
landing between the lock's acquire and its release leaves it held, and the thread's next traced
file blocks on it for good (run 48581487212, shard 7, held until the job's limit).

The lock guards one step, "add this file's line set to the data dict if absent". The C tracer
(the only core this run uses: Python 3.12, no COVERAGE_CORE) does that step in C with the GIL
held, so it is atomic without the lock; the lock only matters to the pure-Python tracer. This
plugin makes the lock calls no-ops at import, before pytest-cov starts coverage in the
controller or any xdist worker. It refuses a run that could get another core: the C
extension missing (the import below fails) or COVERAGE_CORE naming one.

Tracing slows every test, so a pytest-timeout limit that names a hang in the plain run (the
``--timeout`` option, a ``@pytest.mark.timeout`` mark) is crossed by a healthy test here
(test_join_guard's 5 s mark, test_role_surface's 300 s). This run multiplies every limit by
``TIMEOUT_FACTOR``, so a timeout still names a hang. The plain unit run keeps its limits.
"""

from __future__ import annotations

import os

import pytest
from coverage.collector import Collector
from coverage.tracer import CTracer  # noqa: F401  without the C tracer coverage would use the Python one

if os.environ.get("COVERAGE_CORE", "ctrace") != "ctrace":
    raise RuntimeError(
        "coverage_map_plugin: the data lock is dropped only for the C tracer; "
        f"COVERAGE_CORE={os.environ['COVERAGE_CORE']!r}"
    )


def _no_lock(self: Collector) -> None:
    """The C tracer's dict insert is atomic under the GIL (module docstring)."""


Collector.lock_data = _no_lock  # type: ignore[method-assign]
Collector.unlock_data = _no_lock  # type: ignore[method-assign]


TIMEOUT_FACTOR = 4


def _limit(marker: pytest.Mark) -> float | None:
    """The marker's timeout seconds, None when the marker states none."""
    if marker.args:
        return marker.args[0]
    return marker.kwargs.get("timeout")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Scale each test's limit by TIMEOUT_FACTOR: its mark's, else the --timeout option's, else the ini's.

    Done per item, not by rewriting the option, because xdist hands the controller's option values
    to every worker and a rewrite would be scaled again there.
    """
    option = config.getoption("timeout")
    default = option if option is not None else float(config.getini("timeout") or 0)
    for item in items:
        marker = item.get_closest_marker("timeout")
        limit = _limit(marker) if marker is not None else default
        if not limit:  # no limit, or 0 / None: pytest-timeout's "disabled" stays disabled
            continue
        kwargs = {k: v for k, v in marker.kwargs.items() if k != "timeout"} if marker else {}
        # append=False puts it ahead of the test's own mark, which get_closest_marker reads first.
        item.add_marker(pytest.mark.timeout(limit * TIMEOUT_FACTOR, **kwargs), append=False)
