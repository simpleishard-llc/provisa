# Copyright (c) 2026 Kenneth Stott
# Canary: 35749df1-820e-4a7b-a9c2-9a113f253a81
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one way a test launches the process in a region (REQ-1916, REQ-1922).

``process_region`` holds the launch as process state: the node's region and the regions the
platform declares; ``process_mode`` holds the mode it was launched in. A test that binds a launch
of its own does it inside ``kept_launch`` (or the ``region_launch`` fixture), which puts the whole
launch back as it was, mode included, so no later test runs in it. tests/unit/conftest.py and
tests/integration/conftest.py fail any test that leaves the launch or the mode changed (the
integration lane through ``_no_test_leaves_the_launch_changed`` and
``_no_test_leaves_the_process_mode_changed`` below).
"""

# Requirements: REQ-1916, REQ-1922

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from provisa.core import process_mode, process_region

Bind = Callable[..., str]


def launch_state() -> tuple[str | None, tuple[str, ...]]:
    """Everything the launch binds in ``process_region``."""
    return process_region._region, process_region._platform_regions


def restore_launch(state: tuple[str | None, tuple[str, ...]]) -> None:
    process_region._region, process_region._platform_regions = state


@contextmanager
def kept_launch() -> Iterator[Bind]:
    """Yields ``process_region.bind_launch``; the launch (region, platform regions and process
    mode) is put back as it was on exit."""
    was = launch_state()
    was_mode = process_mode.mode()
    try:
        yield process_region.bind_launch
    finally:
        restore_launch(was)
        process_mode.set_mode(was_mode)


@pytest.fixture
def region_launch() -> Iterator[Bind]:
    """``process_region.bind_launch`` for the test; the launch, mode included, is put back after
    it."""
    with kept_launch() as bind:
        yield bind


@pytest.fixture(autouse=True)
def _no_test_leaves_the_launch_changed() -> Iterator[None]:
    """Autouse in a conftest that imports it. The process's launch (``process_region``: its region
    and the platform's regions) is process state every later test reads. A test that binds one
    does it through ``kept_launch`` / ``region_launch``, which put it back; a test that leaves it
    changed fails here, by name, and the launch is put back so the next test is not judged by it."""
    before = launch_state()
    yield
    after = launch_state()
    if after != before:
        restore_launch(before)
        pytest.fail(
            f"the test left the process launch changed: (region, platform regions) was {before}, "
            f"is {after}; bind a launch only through tests.region_launch (kept_launch / "
            "region_launch)",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _no_test_leaves_the_process_mode_changed() -> Iterator[None]:
    """Autouse in a conftest that imports it, right after ``_no_test_leaves_the_launch_changed``.
    The process's mode (``process_mode``: every, query or coordinator, REQ-1916) is process state
    every later test reads: a coordinator answers data requests 503 and a query node answers the UI
    503. A test that sets a mode does it inside ``kept_launch`` / ``region_launch`` or puts the one
    it found back; a test that leaves it changed fails here, by name, and the mode is put back so
    the next test is not judged by it."""
    before = process_mode.mode()
    yield
    after = process_mode.mode()
    if after != before:
        process_mode.set_mode(before)
        pytest.fail(
            f"the test left the process mode changed: it was {before!r}, is {after!r}; a test "
            "that sets a mode (process_mode.set_mode, PROVISA_MODE through "
            "process_region.bind_from_environment) does it inside tests.region_launch "
            "(kept_launch / region_launch) or puts the one it found back",
            pytrace=False,
        )


#: A platform declaring the two regions most tests launch in.
EU_US = {
    "regions": [
        {"id": r, "description": f"The {r} region", "purposes": ["residency"]} for r in ("eu", "us")
    ]
}
