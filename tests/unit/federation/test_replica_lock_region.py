# Copyright (c) 2026 Kenneth Stott
# Canary: 0b3044d0-700e-4af6-ae7d-28206e00c174
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1915, REQ-1922: one build of a replica at a time is a limit each cluster applies to itself.
Each region builds a table's copy into its own store, so a build in eu and one in us do not wait on
each other; two builds of it in one region still do. The one implicit region keeps today's name."""

# Requirements: REQ-1915, REQ-1922
from __future__ import annotations

import uuid

import pytest

from tests.region_launch import launch_state, restore_launch

from provisa.core import process_region
from provisa.federation.replica_locks import BuildLocks, replica_lock_name

pytestmark = pytest.mark.unit

# PostgreSQL advisory locks are held server-wide, not per database, and every xdist worker's
# control plane is a database on one server: each worker process names an org of its own, or a
# replica lock another worker's test holds reads here as another build's.
ORG = f"org1{uuid.uuid4().hex[:8]}"
KEY = ("src", "public", "orders")
_PLATFORM = {
    "regions": [
        {"id": "eu", "description": "The eu region", "purposes": ["residency"]},
        {"id": "us", "description": "The us region", "purposes": ["residency"]},
    ]
}


@pytest.fixture
def region():
    was = launch_state()
    yield process_region
    restore_launch(was)


def test_the_implicit_region_keeps_its_lock_name(region):
    region.bind_launch(None, requested=None)
    assert replica_lock_name(ORG, KEY) == f"{ORG}|src|public|orders"


async def test_two_regions_build_one_table_at_once_and_one_region_builds_it_once(
    region, control_plane
):
    locks = BuildLocks(control_plane.url)
    region.bind_launch(_PLATFORM, requested="eu")
    eu, eu_again = locks.claim(), locks.claim()
    region.bind_launch(_PLATFORM, requested="us")
    us = locks.claim()
    try:
        region.bind_launch(_PLATFORM, requested="eu")
        assert eu.try_replica(ORG, KEY)
        assert not eu_again.try_replica(ORG, KEY)  # one build of eu's copy at a time
        region.bind_launch(_PLATFORM, requested="us")
        assert us.try_replica(ORG, KEY)  # us builds its own copy beside eu's
    finally:
        eu.close()
        eu_again.close()
        us.close()
