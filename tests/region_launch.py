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
platform declares. A test that binds a launch of its own does it inside ``kept_launch`` (or the
``region_launch`` fixture), which puts the whole launch back as it was, so no later test runs in
it. tests/unit/conftest.py and tests/integration/conftest.py fail any test that leaves the launch
changed (the integration lane through ``_no_test_leaves_the_launch_changed`` below).
"""

# Requirements: REQ-1916, REQ-1922

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from provisa.core import process_region

Bind = Callable[..., str]


def launch_state() -> tuple[str | None, tuple[str, ...]]:
    """Everything the launch binds in ``process_region``."""
    return process_region._region, process_region._platform_regions


def restore_launch(state: tuple[str | None, tuple[str, ...]]) -> None:
    process_region._region, process_region._platform_regions = state


@contextmanager
def kept_launch() -> Iterator[Bind]:
    """Yields ``process_region.bind_launch``; the launch is put back as it was on exit."""
    was = launch_state()
    try:
        yield process_region.bind_launch
    finally:
        restore_launch(was)


@pytest.fixture
def region_launch() -> Iterator[Bind]:
    """``process_region.bind_launch`` for the test; the launch is put back after it."""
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


#: A platform declaring the two regions most tests launch in.
EU_US = {
    "regions": [
        {"id": r, "description": f"The {r} region", "purposes": ["residency"]} for r in ("eu", "us")
    ]
}
