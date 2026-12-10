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
"""

from __future__ import annotations

import os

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
