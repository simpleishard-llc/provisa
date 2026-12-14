# Copyright (c) 2026 Kenneth Stott
# Canary: acbcddae-89b7-4e02-9dfb-1077a0fe22dd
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

import socket
import time
from pathlib import Path

import pytest

from provisa.cache import room
from provisa.core.fake_redis_server import FakeRedisServer
from provisa.core.port_lease import lease_ports
from provisa.core.redis_factory import make_redis
from tests.embedded_redis import start_local_redis

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]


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


def test_a_reply_larger_than_the_socket_takes_at_once_arrives_whole(url):
    """The storefront demo's first query, sent four times at once, was cut off part answered
    (demo-bundles run 49241011688): its kept answer was read back from the fakeredis server, which
    closed the connection on any reply its client had not yet made room for."""
    value = b"v" * 8_000_000
    host, port = url.removeprefix("redis://").split("/")[0].split(":")
    with socket.socket() as client:
        client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        client.settimeout(60)
        client.connect((host, int(port)))
        client.sendall(b"*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$%d\r\n%s\r\n" % (len(value), value))
        with client.makefile("rb") as replies:
            assert replies.readline() == b"+OK\r\n"
            client.sendall(b"*2\r\n$3\r\nGET\r\n$1\r\nk\r\n")
            time.sleep(0.5)  # the reply is sent before any of it is read
            # Whole, and compared by length first: a failure prints no eight megabytes.
            reply = replies.readline()
            assert len(reply) == len(value) + 3
            assert reply == b"+" + value + b"\r\n"


def test_every_launcher_serves_its_nodes_this_server():
    """``start-ui-install.sh --demo`` of a demo in regions, and launch-demo-regions.sh, each gave
    their nodes a fakeredis server of their own making, which answered no INFO: a kept answer's
    first query was a 500 there too."""
    made = [
        path
        for pattern in ("*.sh", "scripts/**/*.sh", "scripts/**/*.py", "provisa/**/*.py")
        for path in _REPO.glob(pattern)
        if "TcpFakeServer" in path.read_text()
    ]
    assert [p.relative_to(_REPO).as_posix() for p in made] == ["provisa/core/fake_redis_server.py"]
    for launcher in ("start-ui-install.sh", "scripts/launch-demo-regions.sh"):
        assert "-m provisa.core.fake_redis_server" in (_REPO / launcher).read_text(), launcher
