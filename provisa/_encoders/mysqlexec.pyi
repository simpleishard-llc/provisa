# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2415: provisa._encoders.mysqlexec (rust/ops/mysqlexec), the MySQL driver in Rust.

import datetime
import decimal
from typing import final

_Value = (
    int
    | float
    | decimal.Decimal
    | datetime.datetime
    | datetime.date
    | datetime.timedelta
    | str
    | bytes
    | None
)

class MySQLError(Exception):
    """A failure of the driver: ``args`` are ``(kind, code, message, sqlstate)``, ``kind`` one of
    ``server`` (the server's error packet), ``client`` (PyMySQL's client error number),
    ``pool_timeout`` and ``closed``."""

@final
class Pool:
    """A source's pool. ``least`` connections are opened at once, so an unreachable source fails
    here. ``trusted``: the authorities a server's certificate is checked against (DER), None for
    no TLS. ``session``: the statements each new connection runs after it signs in."""

    def __new__(
        cls,
        host: str,
        port: int,
        user: str,
        password: bytes,
        database: str | None,
        *,
        trusted: list[bytes] | None,
        session: list[str],
        least: int,
        most: int,
        connect_timeout_s: float,
    ) -> Pool: ...
    @property
    def name(self) -> str:
        """``mysql:host:port/database``."""
    def lend(self, wait_s: float) -> Lent:
        """A connection, waiting at most ``wait_s`` for one (MySQLError ``pool_timeout`` past it)."""
    def counts(self) -> tuple[int, int]:
        """``(open, idle)``."""
    def close(self) -> None:
        """Close every idle connection; one still lent closes as it comes back."""

@final
class Lent:
    """A connection lent to one caller."""

    @property
    def thread_id(self) -> int:
        """The server's thread for this connection."""
    @property
    def no_backslash_escapes(self) -> bool:
        """Whether the server reads a backslash in a string as itself."""
    @property
    def in_rows(self) -> bool:
        """Whether a result's rows are still arriving."""
    @property
    def in_transaction(self) -> bool:
        """Whether the server's last answer that tells its status was given inside a transaction:
        an error tells none, so ``ping`` first."""
    @property
    def autocommit(self) -> bool:
        """Whether that answer was given with autocommit on."""
    def ping(self) -> None:
        """Ask the server for an answer that tells its status (COM_PING)."""
    def query(self, sql: bytes) -> RawResult | Done:
        """The whole of ``sql``'s first result."""
    def start(self, sql: bytes) -> list[str] | Done:
        """Send ``sql`` and read its head: its column names, or a ``Done``."""
    def next_rows(self, most: int) -> RawResult:
        """Up to ``most`` more rows of the result being read; none once it has ended."""
    def kill(self) -> None:
        """End the running statement with KILL QUERY from a second connection; this one is closed
        when given back."""
    def give_back(self) -> None:
        """Back to the pool, kept when it can serve the next statement and was not killed."""
    def discard(self) -> None:
        """Closed, its place in the pool freed."""

@final
class Done:
    """What a statement with no rows said."""

    @property
    def affected(self) -> int: ...
    @property
    def insert_id(self) -> int: ...

@final
class RawResult:
    """Rows as the server sent them, each cell its text-protocol bytes."""

    def __len__(self) -> int: ...
    @property
    def columns(self) -> list[str]: ...
    @property
    def rules(self) -> list[str]: ...
    def rows(self) -> list[tuple[_Value, ...]]:
        """Each row as the values PyMySQL's converters make of it."""
