# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2068, REQ-2399: the fakeredis servers a demo's build, its visitor walk and the local test
platform give a Provisa node by URL. To the node each is a Redis server like any other, so each
cache write asks it for room (INFO memory) first."""

# Requirements: REQ-2068, REQ-2399

from __future__ import annotations

import pytest

from provisa.cache import room
from provisa.core.fake_redis_server import FakeRedisServer
from provisa.core.port_lease import lease_ports
from provisa.core.redis_factory import make_redis
from tests.embedded_redis import start_local_redis

pytestmark = pytest.mark.unit


@pytest.fixture(params=["own process", "this process"])
def url(request):
    if request.param == "own process":
        server = FakeRedisServer()
        served = server.url
    else:
        [port] = lease_ports(1)
        server = start_local_redis(port)
        served = server.url()
    yield served
    server.stop()


async def test_a_cache_write_finds_room_in_it(url):
    """Every published demo's first query answered 500, "unknown command 'info'" (demo-bundles run
    49238691156): fakeredis answers no INFO, which each cache write has read since REQ-2399."""
    redis = make_redis(url, decode_responses=False)
    try:
        async with room.claim(redis, 1000) as fits:
            assert fits
            await redis.set("k", b"v")
        assert await redis.get("k") == b"v"
    finally:
        await redis.aclose()
