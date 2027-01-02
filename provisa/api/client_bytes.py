# Copyright (c) 2027 Kenneth Stott
# Canary: 5c0e7b42-91d8-4f6a-a3b5-e27d10f4986c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How much of an HTTP answer its client's socket has taken (REQ-1174).

uvicorn tells an application neither that a client left before it had all of an answer, nor how much
of it that client had. :func:`counting` makes the protocol class that says so to
:class:`provisa.core.egress.AnswerMiddleware`: it knows the connection's bytes by their place in all
that was written to it, and its transport how far of them the client's socket has come. Behind the
compiled listener that is the listener's own count (:mod:`provisa.api.compiled_listener`).

With TLS and no compiled listener (the MCP server's, and Windows) the count is of what TLS has given
the event loop's socket, which may hold some of it yet."""

# Requirements: REQ-1174

from __future__ import annotations

import functools
import logging
from collections import deque
from typing import TYPE_CHECKING, Any

from provisa.core.egress import CLIENT_BYTES

if TYPE_CHECKING:
    import uvicorn

    from provisa.usage.delivery import Answer

logger = logging.getLogger("uvicorn.error")


class CountedTransport:
    """uvicorn's own ``transport`` to a client, counting what is written to it and what its socket
    took."""

    def __init__(self, transport: Any) -> None:
        self._transport = transport
        self.written = 0
        self._taken = 0
        self._over = False
        self.is_closing = transport.is_closing
        self.get_extra_info = transport.get_extra_info

    def made(self) -> None:
        """The protocol has it. From here nothing waits unseen: the protocol is paused as soon as
        the socket takes no more, and resumed once it has all of it. The kernel's own buffer keeps
        the client supplied."""
        # asyncio pauses above the limit, and with TLS at it: at 0 it would be paused for good.
        tls = self._transport.get_extra_info("sslcontext") is not None
        self._transport.set_write_buffer_limits(1 if tls else 0)

    def write(self, data: bytes) -> None:
        self._transport.write(data)
        self.written += len(data)
        # A transport whose socket failed has dropped what it held, and is closing.
        if self._transport.get_write_buffer_size() == 0 and not self._transport.is_closing():
            self._taken = self.written

    def resumed(self) -> None:
        """The socket took all that waited (a transport that drops it resumes nobody)."""
        self._taken = self.written

    def lost(self) -> None:
        self._over = True

    def ask(self, _until: int) -> tuple[int, bool]:
        """The bytes the client's socket took, and whether it will take no more. The protocol is
        resumed, or loses the connection, when that changes."""
        return self._taken, self._over

    def __getattr__(self, name: str) -> Any:
        return getattr(self._transport, name)


class Sending:
    """One answer, on its way through a connection."""

    def __init__(self, client: Any, answer: Answer) -> None:
        self._client = client
        self._answer = answer
        self.at = 0  # how much of the connection is written, as this answer last saw it
        self._given = 0  # bytes of the body
        # Each message of the body not yet known to be the client's: where its own bytes end in the
        # connection at the latest, and how many they are and the body has with them.
        self._marks: deque[tuple[int, int, int]] = deque()

    def begun(self) -> None:
        """The head is written."""
        self.at = self._client.transport.written

    def written(self, n_bytes: int) -> int:
        """A message of ``n_bytes`` of the body was sent: how many the server wrote, all or none (it
        drops what it is given for a client that left)."""
        ends = self._client.transport.written
        if ends - self.at < n_bytes:
            return 0
        self.at = ends
        self._given += n_bytes
        self._marks.append((ends, n_bytes, self._given))
        return n_bytes

    def look(self) -> None:
        """Count what the client has, and be told of the rest when a record waits for it."""
        answer = self._answer
        self._client.look(self, self.at if answer.waits else 0)

    def reached(self, taken: int) -> bool:
        """The client has ``taken`` bytes of the connection. Whether a record waits for more."""
        marks, answer, whole = self._marks, self._answer, None
        while marks and marks[0][0] <= taken:
            whole = marks.popleft()[2]
        if marks:
            # Of a message under way, no more than is surely the body's: what frames it (a chunk's
            # size) may be all that is missing, or all that came.
            ends, n_bytes, given = marks[0]
            whole = max(given - n_bytes, given - (ends - taken))
        if whole is not None:
            answer.reached(whole)
        return answer.waits

    def over(self) -> None:
        """The client is sent no more."""
        self._answer.left()


@functools.cache  # one class for each of uvicorn's
def counting(protocol: type[Any]) -> type[Any]:
    """``protocol`` (uvicorn's, of HTTP), which tells the application what its clients were sent."""

    class CountingProtocol(protocol):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.app_state = {**self.app_state, CLIENT_BYTES: self}
            # The answers a record waits for, oldest first.
            self._provisa_sending: list[Sending] = []

        def provisa_transport(self, transport: Any) -> Any:
            """The transport that counts what is written to ``transport``."""
            return CountedTransport(transport)

        def connection_made(self, transport: Any) -> None:
            super().connection_made(self.provisa_transport(transport))
            self.transport.made()

        def resume_writing(self) -> None:
            self.transport.resumed()
            super().resume_writing()
            self.provisa_told()

        def connection_lost(self, exc: Exception | None) -> None:
            super().connection_lost(exc)
            self.transport.lost()
            self.provisa_told()

        # What the application's side calls, on the event loop's thread.

        def answering(self, answer: Answer) -> Sending:
            sending = Sending(self, answer)
            # A part ends on the request's thread.
            answer.told(functools.partial(self.loop.call_soon_threadsafe, sending.look))
            return sending

        def look(self, sending: Sending, until: int) -> None:
            """Count what the client has for ``sending``; be told when it has ``until``."""
            if sending not in self._provisa_sending:
                self._provisa_sending.append(sending)
            self._provisa_count(until)

        def provisa_told(self) -> None:
            """The client has more, or will have no more."""
            if self._provisa_sending:
                self._provisa_count(self._provisa_sending[-1].at)

        def _provisa_count(self, until: int) -> None:
            taken, over = self.transport.ask(until)
            waiting = []
            for sending in self._provisa_sending:
                try:
                    if over:
                        sending.reached(taken)
                        sending.over()
                    elif sending.reached(taken):
                        waiting.append(sending)
                except Exception:  # a record that could not be handed over keeps back no other
                    logger.exception("The audit records of an answer were not handed over")
            self._provisa_sending = waiting

    return CountingProtocol


def count_client_bytes(config: uvicorn.Config) -> None:
    """Have the server of ``config`` say what its clients were sent."""
    if not config.loaded:
        config.load()
    config.http_protocol_class = counting(config.http_protocol_class)
