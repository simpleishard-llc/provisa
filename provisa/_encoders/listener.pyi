# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.listener (rust/ops/listener), the compiled listener.

from os import PathLike
from typing import final

from provisa._encoders.http_graphql import Adapter

_Address = tuple[str, int]

@final
class Sent:
    """What one connection's client has been sent of what Python wrote to its socket."""

    @property
    def number(self) -> int:
        """The connection's, among those of its listener."""

    def ask(self, until: int) -> tuple[int, bool]:
        """The bytes its client's socket has taken, and whether it will take no more. When they are
        fewer than ``until``, ``news`` names the connection once they are not, or none will follow.
        Never waits."""

@final
class Listener:
    """One event-loop thread, which never takes the GIL, on ``sockets``: descriptors that are
    listening already and are the listener's from here on. A read ``adapter`` has kept is answered
    here, and a connection so answered is closed after ``keep_alive_s`` without another request;
    everything else is Python's. ``certificate`` and ``key`` are PEM
    files; without them the clients speak plain HTTP. OSError for files TLS cannot be served
    from, NotImplementedError on Windows."""

    def __new__(
        cls,
        sockets: list[int],
        *,
        keep_alive_s: float,
        adapter: Adapter | None = None,
        certificate: str | PathLike[str] | None = None,
        key: str | PathLike[str] | None = None,
        only_tls_1_3: bool = False,
    ) -> Listener: ...
    def fileno(self) -> int:
        """Readable when ``news`` has something to say."""

    def news(
        self,
    ) -> tuple[list[tuple[int, _Address, _Address, Sent]], list[int], list[str], bool]:
        """What happened since the last call: each connection Python is to serve, as its socket's
        descriptor (the caller's from here on), the client's address, the address it dialled and
        what its client is sent; the connections ``Sent.ask`` has an answer for; failures for the log; and whether the thread has ended. Never waits."""

    def stop(self) -> None:
        """Accept no more and close what has sent nothing. The thread ends once the connections
        Python has are closed. Never waits."""
