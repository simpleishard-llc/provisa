# Copyright (c) 2026 Kenneth Stott
# Canary: 63a49cca-4099-4a71-8e5d-988b44c22f39
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A fakeredis server of its own process, for the runs that start throwaway region nodes (REQ-2068):
a demo in regions names a cache store by URL (``stores: cache``), which those nodes share -- the
bundle build's seeding nodes (scripts/demo_bundle.py) and the demo image's check of the regions
tier (provisa.api.demo_template_prepare).

    python -m provisa.core.fake_redis_server PORT

serves one on loopback until it is stopped."""

# Requirements: REQ-2068, REQ-2399

from __future__ import annotations

import io
import selectors
import socket
import subprocess
import sys

import fakeredis
from fakeredis._commands import command
from fakeredis._fakesocket import FakeSocket
from fakeredis._tcp_server import TCPFakeRequestHandler

#: A Redis with no limit set, which is what fakeredis is: it counts no memory and refuses no write.
_INFO_MEMORY = b"# Memory\r\nused_memory:0\r\nmaxmemory:0\r\n"


@command(name="info", fixed=(), repeat=(bytes,))
def _info(_socket: FakeSocket, *_sections: bytes) -> bytes:
    """INFO, which fakeredis has none of and a node asks before every cache write (cache.room)."""
    return _INFO_MEMORY


class _WholeReplies(io.BufferedIOBase):
    """Writes each reply whole to a client's socket, which fakeredis makes non-blocking: one larger
    than the socket takes at once waits until the client has read some of it. Written with
    ``sendall``, as fakeredis does, such a reply failed part sent and the client was cut off."""

    def __init__(self, client: socket.socket) -> None:
        self._client = client

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        left = memoryview(data).cast("B")
        whole = len(left)
        while left:
            try:
                left = left[self._client.send(left) :]
            except BlockingIOError:
                with selectors.DefaultSelector() as room:
                    room.register(self._client, selectors.EVENT_WRITE)
                    room.select()
        return whole


class _Handler(TCPFakeRequestHandler):
    def setup(self) -> None:
        super().setup()
        self.writer.writer = _WholeReplies(self.connection)


def served(port: int) -> fakeredis.TcpFakeServer:
    """A fakeredis server on loopback ``port``, not serving yet, that a Provisa node can use as
    its Redis: it answers INFO too, and a reply of any size."""
    setattr(FakeSocket, _info.__name__, _info)
    server = fakeredis.TcpFakeServer(("127.0.0.1", port), server_type="redis")
    server.RequestHandlerClass = _Handler
    return server


class FakeRedisServer:
    """Started when made, on a leased loopback port, and taking clients once made; :attr:`url`
    names it until :meth:`stop`."""

    def __init__(self) -> None:
        from provisa.core.port_lease import lease_ports

        [port] = lease_ports(1)
        self.url = f"redis://127.0.0.1:{port}/0"
        self._process = subprocess.Popen(
            [sys.executable, "-m", "provisa.core.fake_redis_server", str(port)],
            stdout=subprocess.PIPE,
        )
        assert self._process.stdout is not None  # PIPE above
        if not self._process.stdout.readline():
            raise RuntimeError(f"the fakeredis server ended with {self._process.wait()}")

    def stop(self) -> None:
        self._process.terminate()
        self._process.wait(timeout=30)
        assert self._process.stdout is not None
        self._process.stdout.close()


if __name__ == "__main__":
    _server = served(int(sys.argv[1]))
    # Bound and listening: a client that connects from here on is taken.
    print(f"listening on {_server.server_address[1]}", flush=True)
    _server.serve_forever()
