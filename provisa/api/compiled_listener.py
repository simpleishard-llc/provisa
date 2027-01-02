# Copyright (c) 2026 Kenneth Stott
# Canary: 3c6f0a1d-92be-4d57-8e14-b07a5c2d9f68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled listener in front of uvicorn, inside a worker's process (REQ-2404).

``provisa._encoders.listener`` accepts on the worker's HTTP socket on a thread of its own, without
the GIL. Every client connection that sends something reaches uvicorn's own protocol on this
process's event loop, over a socket pair, as the bytes the client sent: parsing, routing, limits,
keep-alive, WebSockets and errors are uvicorn's, as they are on a socket of its own. The shape is
docs/arch/compiled-operations.md, section 7.

Loaded only where http_listener.py puts it in front; that module says when.
"""

# Requirements: REQ-2404, REQ-1900

from __future__ import annotations

import asyncio
import functools
import logging
import os
import resource
import socket
import ssl
import sys
from typing import TYPE_CHECKING, Any

from provisa._encoders.listener import Listener, Sent
from provisa.api import http_graphql

if TYPE_CHECKING:
    import uvicorn

    from provisa._encoders.http_graphql import Adapter

logger = logging.getLogger("uvicorn.error")

Address = tuple[str, int]

_PUBLIC = (socket.AF_INET, socket.AF_INET6)

#: Descriptors a client connection takes: the client's socket and both ends of its pair.
_DESCRIPTORS = 3
#: The most descriptors macOS lets a process ask for whatever the machine's settings (OPEN_MAX).
_DARWIN_OPEN_MAX = 10240

#: ``uvicorn.Config`` TLS settings the compiled listener does not have. Provisa sets none of them,
#: but uvicorn reads them from UVICORN_* variables, so one that is set is refused by name.
_UNSERVED_TLS = (
    "ssl_keyfile_password",
    "ssl_ca_certs",
    "ssl_ciphers",
    "ssl_context_factory",
)


class _ClientSocket:
    """What uvicorn reads of a connection's socket: the two addresses."""

    __slots__ = ("_client", "_server")

    def __init__(self, client: Address, server: Address) -> None:
        self._client = client
        self._server = server

    def getpeername(self) -> Address:
        return self._client

    def getsockname(self) -> Address:
        return self._server


class _ClientTransport:
    """The transport of a connection's pair, describing the client's connection. What is written to
    it is the client's once the listener says so (``client_bytes.CountedTransport``)."""

    def __init__(
        self, pair: Any, client: Address, server: Address, tls: ssl.SSLContext | None, sent: Sent
    ) -> None:
        self._pair = pair
        self.written = 0
        self.ask = sent.ask
        self._client = {
            "socket": _ClientSocket(client, server),
            "peername": client,
            "sockname": server,
            "sslcontext": tls,
        }
        # The per-answer calls go straight to the pair's own.
        self._write = pair.write
        self.is_closing = pair.is_closing

    def write(self, data: bytes) -> None:
        self.written += len(data)
        self._write(data)

    def made(self) -> None:
        """The pair keeps asyncio's own limits: what it holds is not the client's in any case."""

    def resumed(self) -> None:
        """The pair took what waited; the client may not have."""

    def lost(self) -> None:
        """The pair is closed; the listener may still be sending what it took from it."""

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        if name in self._client:
            found = self._client[name]
            return default if found is None else found
        return self._pair.get_extra_info(name, default)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._pair, name)


class CompiledFront:
    """A server's public sockets on the compiled listener. It stands in ``uvicorn.Server.servers``
    where the event loop's own server stood, so uvicorn stops it and waits for it as it did."""

    def __init__(self, server: uvicorn.Server, sockets: list[int], adapter: Adapter | None) -> None:
        config = server.config
        self._server = server
        self._loop = asyncio.get_running_loop()
        self._tls = config.ssl
        self._stopping = False
        self._opening: set[asyncio.Task[None]] = set()
        self._ended = asyncio.Event()
        # The connections with an answer whose records wait for its last byte, by their number.
        self._waiting: dict[int, Any] = {}
        self._protocol = self._protocol_class()
        tls: dict[str, Any] = {}
        if config.ssl is not None:
            tls = {
                "certificate": config.ssl_certfile,
                # Without a key file the certificate's own file holds the key (ssl.load_cert_chain).
                "key": config.ssl_keyfile or config.ssl_certfile,
                "only_tls_1_3": config.ssl.minimum_version == ssl.TLSVersion.TLSv1_3,
            }
        self._listener = Listener(
            sockets, keep_alive_s=config.timeout_keep_alive, adapter=adapter, **tls
        )
        self._loop.add_reader(self._listener.fileno(), self._read_news)

    def _protocol_class(self) -> type[Any]:
        front, server = self, self._server
        uvicorns: Any = server.config.http_protocol_class

        class ClientProtocol(uvicorns):
            """uvicorn's HTTP protocol, told of the client instead of the pair."""

            def __init__(self, client: Address, dialled: Address, sent: Sent) -> None:
                super().__init__(
                    config=server.config,
                    server_state=server.server_state,
                    app_state=server.lifespan.state,
                )
                self._provisa_addresses = (client, dialled)
                self._provisa_sent = sent

            def provisa_transport(self, transport: Any) -> Any:
                return _ClientTransport(
                    transport, *self._provisa_addresses, front._tls, self._provisa_sent
                )

            def _provisa_count(self, until: int) -> None:
                super()._provisa_count(until)
                # Until the listener has said the rest, also once the pair is closed.
                if self._provisa_sending:
                    front._waiting[self._provisa_sent.number] = self
                else:
                    front._waiting.pop(self._provisa_sent.number, None)

            def connection_made(self, transport: Any) -> None:
                super().connection_made(transport)
                if front._stopping:
                    # uvicorn has already told its connections to finish; this one has asked for
                    # nothing uvicorn has read, and ends as such a connection does.
                    self.shutdown()

        return ClientProtocol

    def _read_news(self) -> None:
        arrivals, sent, troubles, ended = self._listener.news()
        for trouble in troubles:
            logger.error(trouble)
        for number in sent:
            if (waiting := self._waiting.get(number)) is not None:
                waiting.provisa_told()
        for descriptor, client, dialled, tally in arrivals:
            pair = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM, 0, descriptor)
            opening = self._loop.create_task(self._open(pair, client, dialled, tally))
            self._opening.add(opening)
            opening.add_done_callback(self._opened)
        if ended and not self._ended.is_set():
            self._loop.remove_reader(self._listener.fileno())
            self._ended.set()
            if not self._stopping:
                # Nothing accepts any more: the worker ends, and whatever runs it starts another.
                logger.critical("The compiled HTTP listener ended by itself; stopping this worker.")
                self._server.should_exit = True

    async def _open(
        self, pair: socket.socket, client: Address, dialled: Address, sent: Sent
    ) -> None:
        await self._loop.connect_accepted_socket(
            lambda: self._protocol(client, dialled, sent), pair
        )

    def _opened(self, opening: asyncio.Task[None]) -> None:
        self._opening.discard(opening)
        if not opening.cancelled() and (failed := opening.exception()) is not None:
            logger.error("A client connection could not be served", exc_info=failed)

    def close(self) -> None:
        """Stop accepting (uvicorn calls this first at shutdown)."""
        self._stopping = True
        self._listener.stop()
        self._read_news()

    async def wait_closed(self) -> None:
        """Until every client has been sent the last of its answer and its connection is closed."""
        while not self._ended.is_set() and not self._server.force_exit:
            try:
                await asyncio.wait_for(self._ended.wait(), timeout=0.1)
            except TimeoutError:
                continue


async def put_in_front(server: uvicorn.Server) -> None:
    """Move ``server``'s public (TCP) sockets to a compiled listener.

    Called once uvicorn has them listening. A connection it accepted before this is served by it;
    the next is the listener's. A unix socket is nobody's public one and stays."""
    config = server.config
    if config.ssl is not None:
        unserved = [name for name in _UNSERVED_TLS if getattr(config, name)]
        if config.ssl_cert_reqs != ssl.CERT_NONE:
            unserved.append("ssl_cert_reqs")
        if unserved:
            raise RuntimeError(f"The compiled HTTP listener does not serve {', '.join(unserved)}")
    if any(s.family in _PUBLIC for listening in server.servers for s in listening.sockets):
        adapter = await http_graphql.adapter_for(config)
    else:
        return
    stays, taken = [], []
    for listening in server.servers:
        public = [s for s in listening.sockets if s.family in _PUBLIC]
        if not public:
            stays.append(listening)
            continue
        # A second descriptor of the same listening socket: closing uvicorn's leaves it open.
        taken += [os.dup(s.fileno()) for s in public]
        listening.close()
    _allow_descriptors()
    server.servers = [*stays, CompiledFront(server, taken, adapter)]  # pyright: ignore[reportAttributeAccessIssue]
    logger.info("The compiled HTTP listener accepts this worker's connections")


@functools.cache  # once per process: the limit is the process's
def _allow_descriptors() -> None:
    """Raise the process's soft limit on open files so it bounds as many clients as it did."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY:
        wanted = soft * _DESCRIPTORS
        if hard != resource.RLIM_INFINITY:
            wanted = min(wanted, hard)
        if sys.platform == "darwin":
            wanted = max(soft, min(wanted, _DARWIN_OPEN_MAX))
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
        if wanted < soft * _DESCRIPTORS:
            logger.warning(
                "The compiled HTTP listener uses %d open files per client connection, and this "
                "process may have %d",
                _DESCRIPTORS,
                wanted,
            )
