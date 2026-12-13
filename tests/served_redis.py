# Copyright (c) 2026 Kenneth Stott
# Canary: ebb0ca3f-11f3-463c-a198-3b54cdf39fa7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Redis over TCP for tests that read the response cache from outside redis-py: fakeredis holds
the data, and this serves it. Beside fakeredis's own TCP server (``tests.embedded_redis``) it
answers INFO, which every cache write asks for its room (``cache.room``), and waits for a client
without spinning, so a client's time is not spent on the server's other connections.

It runs one command at a time, and a transaction whole, as Redis does."""

from __future__ import annotations

import socketserver
import ssl
import threading
from typing import Any

import fakeredis
import redis


def _written(value: Any, *, bulk: bool = True) -> bytes:
    if value is None:
        return b"$-1\r\n"
    if isinstance(value, Exception):
        said = str(value)
        return b"-" + (said if said.split(" ")[0].isupper() else f"ERR {said}").encode() + b"\r\n"
    if isinstance(value, (list, set, tuple)):
        return b"*%d\r\n" % len(value) + b"".join(_written(v) for v in value)
    if isinstance(value, int):  # a bool too
        return b":%d\r\n" % value
    text = value if isinstance(value, bytes) else str(value).encode()
    return b"$%d\r\n%s\r\n" % (len(text), text) if bulk else b"+%s\r\n" % text


class _Client(socketserver.StreamRequestHandler):
    server: "ServedRedis"
    wbufsize = -1  # an answer leaves whole, and at once
    disable_nagle_algorithm = True

    def handle(self) -> None:
        queued: list[list[bytes]] | None = None
        database = 0
        while head := self.rfile.readline():
            words = []
            for _ in range(int(head[1:])):
                words.append(self.rfile.read(int(self.rfile.readline()[1:]) + 2)[:-2])
            name = words[0].upper()
            if name == b"MULTI":
                queued = []
                answer = _written("OK", bulk=False)
            elif name == b"EXEC":
                assert queued is not None
                answer, queued = self.server.run(database, queued, whole=True), None
            elif queued is not None:
                queued.append(words)
                answer = _written("QUEUED", bulk=False)
            elif name == b"SELECT":
                database = int(words[1])
                answer = _written("OK", bulk=False)
            elif name == b"HELLO":
                answer = b"%1\r\n$5\r\nproto\r\n:3\r\n"
            elif name == b"CLIENT":
                answer = _written("OK", bulk=False)
            elif name == b"INFO":
                answer = _written("# Memory\r\nused_memory:0\r\nmaxmemory:0\r\n")
            else:
                answer = self.server.run(database, [words], whole=False)
            self.wfile.write(answer)
            self.wfile.flush()


class ServedRedis(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 128

    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        self._tls = tls
        super().__init__(("127.0.0.1", 0), _Client)
        self._held = fakeredis.FakeServer()
        self._databases: dict[int, Any] = {}
        self._turn = threading.Lock()
        self._thread = threading.Thread(target=self.serve_forever, name="redis", daemon=True)
        self._thread.start()

    def url(self, database: int = 0) -> str:
        return (
            f"{'rediss' if self._tls else 'redis'}://127.0.0.1:{self.server_address[1]}/{database}"
        )

    def finish_request(self, request: Any, client_address: Any) -> None:
        """On the client's own thread, the handshake too."""
        if self._tls is not None:
            request = self._tls.wrap_socket(request, server_side=True)
        super().finish_request(request, client_address)

    def run(self, database: int, commands: list[list[bytes]], *, whole: bool) -> bytes:
        answers = []
        with self._turn:
            client = self._databases.get(database)
            if client is None:
                client = fakeredis.FakeRedis(server=self._held, db=database)
                client.response_callbacks.clear()  # what Redis says, not what redis-py makes of it
                self._databases[database] = client
            for words in commands:
                try:
                    answers.append(client.execute_command(*words))
                except redis.ResponseError as exc:
                    answers.append(exc)
        return _written(answers if whole else answers[0])

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        self._thread.join(timeout=10)
